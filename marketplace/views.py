#python manage.py process_notification_jobs --interval 5
from django.shortcuts import render, get_object_or_404, redirect
from django.http import JsonResponse, HttpResponse, request
import secrets

from django.template import context
from .models import RiderOrderOffer, CustomerSession, CustomerActivity
import string
from .models import NotificationCampaign, NotificationJob, FreeDeliveryCampaign
from django.db.models import Q
from decimal import Decimal
from django.utils import timezone
from datetime import date, timedelta
import random
from urllib.request import urlopen
from urllib.error import URLError, HTTPError
import math
import re
from .models import CustomerAddress
from django.views.decorators.http import require_GET
from django.conf import settings
from django.contrib import messages
from .models import (
    Category, SubCategory, Store, Product,
    Order, OrderItem, PendingOrder,
    CheckoutLead, Expense, AppUpdateSettings,
    StoreOffer
)
from .cart import Cart
from django.contrib.auth.models import User
from .models import Bundle, StoreTiming
from django.db.models import Count
from django.db.models import Sum
from django.db.models import F
from .models import CouponUsage
from .models import Coupon, CustomerReferral, CustomerReferral, LokaMoneyAccount, LokaMoneyTransaction
from django.core.cache import cache
from decimal import Decimal, ROUND_HALF_UP
from django.urls import reverse
from django.db.models import F
from .models import BundleItem
from .tasks import send_customer_notification_campaign
# from .sms_service import send_sms   ❌ comment

from decimal import Decimal, ROUND_HALF_UP
from .models import Banner
from .models import Store
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from django.conf import settings
import os

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from django.views.decorators.csrf import csrf_exempt
import json
import razorpay
from django.db.models import Avg
from django.views.decorators.http import require_POST
from .models import StoreRating
from .firebase import send_push_notification
from .models import DeviceToken
from django.db.models import Sum
from datetime import datetime
import traceback
from .models import OfferSlider
from .models import Customer, CustomerOTP, CustomerJourneyReward
from django.db import IntegrityError, transaction
from django.contrib.auth.hashers import make_password, check_password
from .services.whatsapp_service import send_login_otp as send_whatsapp_login_otp
from .models import FavoriteOrder
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse
from .models import StorePartnerProfile, PartnerDeviceToken, DeliveryPartnerProfile
from .notification_service import notify_store_partner_new_order
from .rider_dispatch_service import dispatch_order_to_next_rider
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from .firebase import notify_partner_order_alert_cancelled
from .models import SubCategory

def is_global_free_delivery_active():

    campaign = FreeDeliveryCampaign.objects.filter(
        pk=1
    ).first()

    return campaign.is_active if campaign else False

def record_order_placed_activity(order):
    """
    Record a successfully created order in customer funnel analytics.
    """

    try:
        from datetime import timedelta

        cutoff = timezone.now() - timedelta(hours=24)

        # Find the most recent browsing session for this customer.
        analytics_session = (
            CustomerSession.objects
            .filter(
                phone=order.phone,
                last_activity_at__gte=cutoff
            )
            .order_by("-last_activity_at")
            .first()
        )

        if not analytics_session:
            logger.warning(
                "Funnel order tracking skipped: "
                "No matching session for order %s",
                order.id
            )
            return

        # Prevent duplicate order tracking across sessions.
        already_tracked = CustomerActivity.objects.filter(
            event_type="ORDER_PLACED",
            metadata__order_id=str(order.id)
        ).exists()

        if already_tracked:
            return

        CustomerActivity.objects.create(
            session=analytics_session,
            event_type="ORDER_PLACED",
            store=order.store,
            path="/order-success/",
            metadata={
                "order_id": str(order.id),
                "order_total": str(order.total),
                "payment_method": order.payment_method,
            }
        )

        logger.info(
            "Funnel ORDER_PLACED tracked for order %s",
            order.id
        )

    except Exception:
        logger.exception(
            "Failed to record funnel order activity: %s",
            order.id
        )


MAX_CART_QTY = 50

# =====================================================
# LOKA MY JOURNEY CYCLE
# =====================================================

JOURNEY_START_DATE = date(2026, 11, 5)

# =====================================================
# CUSTOMER LOGIN OTP SECURITY
# =====================================================

LOGIN_OTP_COOLDOWN_SECONDS = 30
LOGIN_OTP_MAX_SENDS = 4
LOGIN_OTP_BLOCK_HOURS = 6

def safe_qty(value):

    try:

        qty = int(value)

    except:

        return 1

    if qty < 1:
        return 1

    if qty > MAX_CART_QTY:
        return MAX_CART_QTY

    return qty

font_path = os.path.join(
    settings.BASE_DIR,
    "static/fonts/NotoSans-Regular.ttf"
)

pdfmetrics.registerFont(
    TTFont("Noto", font_path)
)

def is_store_open_cached(store: Store):
    key = f"store_open_{store.id}"
    status = cache.get(key)

    if status is None:
        try:
            status = store.is_open()
        except:
            status = False
        cache.set(key, status, 60)

    return status

def get_cart_details(cart):
    items = []
    subtotal = Decimal(0)

    product_ids = []
    bundle_ids = []

    for item_id in cart.get("items", {}):
        if item_id.isdigit():
            product_ids.append(int(item_id))
        elif item_id.startswith("bundle_"):
            bundle_ids.append(int(item_id.split("_")[1]))

    products = {
        p.id: p for p in Product.objects.filter(id__in=product_ids)
    }

    bundles = {
        b.id: b for b in Bundle.objects.filter(id__in=bundle_ids, is_active=True)
    }

    for item_id, item in cart.get("items", {}).items():

        qty = safe_qty(item.get("quantity", 1))

        if item_id.isdigit():
            product = products.get(int(item_id))
            if not product:
                continue
            price = product.customer_price

        else:
            bundle_id = int(item_id.split("_")[1])
            bundle = bundles.get(bundle_id)
            if not bundle:
                continue
            price = bundle.price

        subtotal += price * qty

    return subtotal

def get_store_offer_details(store, subtotal):

    now = timezone.now()

    offers = list(
        StoreOffer.objects.filter(
            store=store,
            is_active=True,
            start_at__lte=now,
            end_at__gte=now
        ).order_by("min_cart_value", "-discount_percentage")
    )

    if not offers:
        return {
            "store_offer": None,
            "offer_unlocked": False,
            "offer_discount": Decimal("0.00"),
            "offer_remaining": Decimal("0.00"),
            "offer_progress_percent": 0,
        }

    eligible_offers = []

    for offer in offers:

        if subtotal >= offer.min_cart_value:

            discount = (
                subtotal * offer.discount_percentage
            ) / Decimal("100")

            if offer.max_discount is not None:
                discount = min(
                    discount,
                    offer.max_discount
                )

            discount = min(discount, subtotal)

            eligible_offers.append(
                (offer, discount)
            )

    if eligible_offers:

        offer, discount = max(
            eligible_offers,
            key=lambda item: item[1]
        )

        return {
            "store_offer": offer,
            "offer_unlocked": True,
            "offer_discount": discount.quantize(
                Decimal("0.01"),
                rounding=ROUND_HALF_UP
            ),
            "offer_remaining": Decimal("0.00"),
            "offer_progress_percent": 100,
        }

    # Show the closest upcoming offer.
    offer = min(
        offers,
        key=lambda item: item.min_cart_value
    )

    remaining = max(
        Decimal("0.00"),
        offer.min_cart_value - subtotal
    )

    progress = 0

    if offer.min_cart_value > 0:
        progress = min(
            100,
            float(
                subtotal / offer.min_cart_value * 100
            )
        )

    return {
        "store_offer": offer,
        "offer_unlocked": False,
        "offer_discount": Decimal("0.00"),
        "offer_remaining": remaining,
        "offer_progress_percent": progress,
    }

def to_paise(amount):
    return int((Decimal(amount) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

def calculate_order_loka_extra(order):
    total = Decimal("0.00")

    for item in order.items.all():
        item_extra = Decimal(str(item.loka_extra or 0))
        quantity = Decimal(str(item.quantity or 0))

        total += item_extra * quantity

    return total.quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP
    )


def send_sms(*args, **kwargs):
    return True  # dummy function (prevents crash)

import logging
logger = logging.getLogger(__name__)
from django.db import transaction

from django.db import connection


def test_cache(request):

    cache.set("test_key", "Redis Working!", 60)

    value = cache.get("test_key")

    return HttpResponse(value)
# =====================================================
# DISTANCE CALCULATION
# =====================================================
def calculate_distance(lat1, lon1, lat2, lon2):
    R = 6371

    lat1 = math.radians(float(lat1))
    lon1 = math.radians(float(lon1))
    lat2 = math.radians(float(lat2))
    lon2 = math.radians(float(lon2))

    dlat = lat2 - lat1
    dlon = lon2 - lon1

    a = math.sin(dlat/2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon/2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))

    return R * c

BUS_STAND_LAT = 16.579620
BUS_STAND_LON = 74.312661


def get_delivery_distance(lat, lng):
    raw = calculate_distance(lat, lng, BUS_STAND_LAT, BUS_STAND_LON)
    return raw if raw <= 1 else 1 + (raw - 1) * 1.55


def is_free_delivery_for(phone):
    if not re.match(r'^[6-9]\d{9}$', phone or ""):
        return False

    delivered = Order.objects.filter(
        phone=phone,
        status="DELIVERED",
        created_at__date__gte=JOURNEY_START_DATE
    ).count()

    return (delivered + 1) in (5, 10)


def get_delivery_fee(distance, subtotal, free_delivery):
    if free_delivery or subtotal >= 999:
        return Decimal("0")
    if distance <= 2:
        return Decimal("15")
    if distance <= 3:
        return Decimal("18")
    if distance <= 4:
        return Decimal("20")
    if distance <= 5:
        return Decimal("23")
    if distance <= 6:
        return Decimal("27")
    if distance <= 7:
        return Decimal("30")
    return Decimal("40")
# =====================================================
# ROAD DISTANCE CALCULATION - OSRM
# =====================================================

OSRM_BASE_URL = "https://router.project-osrm.org"


def get_road_route_distance(coordinates):
    """
    Calculate actual road distance using OSRM.

    coordinates format:
    [
        (latitude, longitude),
        (latitude, longitude),
        ...
    ]

    Returns:
    {
        "total_distance_km": 5.25,
        "legs_km": [3.25, 2.00]
    }

    Returns None if routing fails.
    """

    if len(coordinates) < 2:
        return None

    try:
        # Validate and normalize coordinates
        normalized = []

        for lat, lon in coordinates:

            lat = float(lat)
            lon = float(lon)

            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                return None

            normalized.append((lat, lon))

        # OSRM expects longitude,latitude
        route_coordinates = ";".join(
            f"{lon},{lat}"
            for lat, lon in normalized
        )

        # Cache based on ordered route coordinates
        cache_key = "loka_road_route_" + "_".join(
            f"{lat:.6f}_{lon:.6f}"
            for lat, lon in normalized
        )

        cached_result = cache.get(cache_key)

        if cached_result is not None:

            logger.info(
                "[LOKA OSRM] CACHE HIT | Road Distance: %.2f km",
                cached_result["total_distance_km"]
            )

            return cached_result

        logger.info("[LOKA OSRM] CACHE MISS | Requesting actual road route")

        url = (
            f"{OSRM_BASE_URL}/route/v1/driving/"
            f"{route_coordinates}"
            "?overview=false&steps=false"
        )

        with urlopen(url, timeout=4) as response:
            data = json.loads(response.read().decode("utf-8"))

        if data.get("code") != "Ok":
            logger.warning("OSRM routing error: %s", data)
            return None

        route = data.get("routes", [])

        if not route:
            return None

        legs = route[0].get("legs", [])

        if len(legs) != len(normalized) - 1:
            return None

        legs_km = [
            float(leg["distance"]) / 1000
            for leg in legs
        ]

        result = {
            "total_distance_km": round(sum(legs_km), 2),
            "legs_km": [round(distance, 2) for distance in legs_km]
        }

        # Cache successful route for 6 hours
        cache.set(cache_key, result, 60 * 60 * 6)

        return result

    except (URLError, HTTPError, TimeoutError, ValueError, KeyError) as e:
        logger.error("LOKA road distance error: %s", e)
        return None

    except Exception:
        logger.exception("Unexpected LOKA road distance error")
        return None


def calculate_total_delivery_road_distance(
    store,
    customer_lat,
    customer_lon,
    stand_lat=16.579620,
    stand_lon=74.312661
):
    """
    LOKA total delivery distance.

    If store coordinates exist:
        Store -> Customer -> Bus Stand

    If store coordinates are missing:
        Customer -> Bus Stand -> Customer

    All distances are road distances.
    """

    try:

        customer = (
            float(customer_lat),
            float(customer_lon)
        )

        stand = (
            float(stand_lat),
            float(stand_lon)
        )

        store_lat = getattr(store, "latitude", None) if store else None
        store_lon = getattr(store, "longitude", None) if store else None

        # Store coordinates available
        if store_lat is not None and store_lon is not None:

            store_location = (
                float(store_lat),
                float(store_lon)
            )

            route = get_road_route_distance([
                store_location,
                customer,
                stand
            ])

            if route is None:
                return None

            return {
                "total_distance_km": route["total_distance_km"],
                "store_to_customer_km": route["legs_km"][0],
                "customer_to_stand_km": route["legs_km"][1],
                "store_location_used": True
            }

        # Store coordinates missing: calculate both directions
        route = get_road_route_distance([
            customer,
            stand,
            customer
        ])

        if route is None:
            return None

        return {
            "total_distance_km": route["total_distance_km"],
            "store_to_customer_km": None,
            "customer_to_stand_km": route["legs_km"][0],
            "store_location_used": False
        }

    except (TypeError, ValueError):
        logger.exception("Invalid coordinates for LOKA road distance")
        return None

# =====================================================
# STORE → CUSTOMER DELIVERY DISTANCE
# =====================================================

def get_store_delivery_distance(store, customer_lat, customer_lon):

    try:
        customer = (
            float(customer_lat),
            float(customer_lon)
        )

        store_lat = getattr(store, "latitude", None) if store else None
        store_lon = getattr(store, "longitude", None) if store else None

        store_id = getattr(store, "id", "Unknown")

        # ---------------------------------
        # STORE COORDINATES AVAILABLE
        # ---------------------------------

        if store_lat is not None and store_lon is not None:

            store_location = (
                float(store_lat),
                float(store_lon)
            )

            # Try OSRM road distance first.
            route = get_road_route_distance([
                store_location,
                customer
            ])

            if route:
                calculated_distance = route["total_distance_km"]
                method = "OSRM ROAD DISTANCE"

            else:
                # Straight-line fallback with existing adjustment.
                raw_distance = calculate_distance(
                    store_location[0],
                    store_location[1],
                    customer[0],
                    customer[1]
                )

                calculated_distance = (
                    raw_distance if raw_distance <= 1
                    else 1 + (raw_distance - 1) * 1.55
                )

                method = "STRAIGHT-LINE FALLBACK"

        # ---------------------------------
        # STORE COORDINATES NOT AVAILABLE
        # ---------------------------------

        else:

            calculated_distance = get_delivery_distance(
                customer[0],
                customer[1]
            )

            method = "BUS STAND FALLBACK"

        # ---------------------------------
        # ADD 1 KM AND ROUND
        # ---------------------------------

        final_distance = int(
            (Decimal(str(calculated_distance)) + Decimal("0.5"))
            .quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )

        logger.info(
            "[LOKA DISTANCE] Store: %s | Method: %s | "
            "Calculated: %.2f km | After +0.5 km: %.2f km | "
            "Final rounded distance: %s km",
            store_id,
            method,
            calculated_distance,
            calculated_distance + 0.5,
            final_distance
        )

        return final_distance

    except (TypeError, ValueError):
        logger.exception(
            "[LOKA DISTANCE] Store delivery distance calculation failed"
        )
        return None


# =====================================================
# STORE DETAIL DELIVERY INFORMATION API
# =====================================================

@require_GET
def store_delivery_info(request, store_id):

    store = get_object_or_404(
        Store,
        id=store_id,
        is_visible=True
    )

    latitude = request.GET.get("latitude")
    longitude = request.GET.get("longitude")

    if latitude is None or longitude is None:
        return JsonResponse({
            "success": False,
            "error": "Customer location is required."
        }, status=400)

    try:
        latitude = float(latitude)
        longitude = float(longitude)

        if not (-90 <= latitude <= 90):
            raise ValueError("Invalid latitude")

        if not (-180 <= longitude <= 180):
            raise ValueError("Invalid longitude")

    except (TypeError, ValueError):
        return JsonResponse({
            "success": False,
            "error": "Invalid customer location."
        }, status=400)

    # Store coordinates must exist for an actual
    # store-to-customer distance calculation.
    if store.latitude is None or store.longitude is None:
        return JsonResponse({
            "success": False,
            "error": "Store location is not configured."
        }, status=503)

    # Calculate store-to-customer road distance.
    distance = get_store_delivery_distance(
        store,
        latitude,
        longitude
    )

    if distance is None:
        return JsonResponse({
            "success": False,
            "error": "Unable to calculate distance."
        }, status=503)

    # LOKA delivery radius.
    delivery_available = distance <= 10

    # Estimated time:
    # 25 minutes preparation + approximately 3 minutes/km.
    estimated_minutes = 25 + (distance * 3)

    eta_min = max(25, int(estimated_minutes - 5))
    eta_max = int(estimated_minutes + 5)

    return JsonResponse({
        "success": True,
        "distance": round(distance, 2),
        "delivery_available": delivery_available,
        "eta_min": eta_min if delivery_available else None,
        "eta_max": eta_max if delivery_available else None
    })
    
# =====================================================
# HOME
# =====================================================
from django.core.paginator import Paginator
from django.core.cache import cache

def home(request):

    page = request.GET.get('page', 1)

    # -------------------------
    # BASIC DATA (NO CACHE)
    # -------------------------
    categories = Category.objects.all()
    stores = Store.objects.filter(
        is_visible=True
    ).prefetch_related('timings')
    banners = Banner.objects.filter(is_active=True).order_by('priority')

    popup_banner = banners.filter(is_popup=True).first()
    main_banner = banners.filter(is_popup=False).first()
    featured_stores = [
        s for s in Store.objects.filter(
            is_featured=True,
            is_visible=True
        ).prefetch_related(
            "product_set",
            "timings"
        ).order_by(
            "featured_priority"
        )
        if is_store_open_cached(s)
    ]

    for store in featured_stores:

        store.featured_products = Product.objects.filter(
            store=store,
            is_featured=True
        )[:4]

    # =====================================================
    # STORES WITH ACTIVE OFFERS
    # =====================================================
    now = timezone.now()

    active_store_offers = StoreOffer.objects.filter(
        is_active=True,
        start_at__lte=now,
        end_at__gte=now,
        store__is_visible=True
    ).select_related("store").order_by(
        "-discount_percentage",
        "min_cart_value"
    )

    offer_store_map = {}

    for offer in active_store_offers:
        store_id = offer.store_id

        if store_id not in offer_store_map:
            offer.store.home_offer = offer
            offer_store_map[store_id] = offer.store

    # Show stores with active offers only when they are open
    offer_stores = [
        store
        for store in offer_store_map.values()
        if is_store_open_cached(store)
    ]

    # =====================================================
    # 🔥 COMBOS (CACHE)
    # =====================================================
    combo_cache_key = "home_combos"

    combo_ids = cache.get(combo_cache_key)

    if not combo_ids:

        all_combos = Bundle.objects.filter(is_active=True, store__is_visible=True)\
            .select_related('store')\
            .prefetch_related('items__product')

        store_status_map = {}

        for c in all_combos:
            sid = c.store.id

            if sid not in store_status_map:
                try:
                    # ✅ optional cache for store open
                    status = is_store_open_cached(c.store)
                except:
                    status = False

                store_status_map[sid] = status

        open_combos = [c for c in all_combos if store_status_map.get(c.store.id)]

        combo_ids = [c.id for c in open_combos[:6]]

        cache.set(combo_cache_key, combo_ids, 60)

    combos = Bundle.objects.filter(
        id__in=combo_ids,
        store__is_visible=True
    ).select_related('store').prefetch_related('items__product')

    # =====================================================
    # 🔥 FEATURED PRODUCTS (CACHE + PAGINATION SAFE)
    # =====================================================
    product_cache_key = "home_featured_ids"

    product_ids = cache.get(product_cache_key)

    if product_ids is None:

        all_products = Product.objects.filter(
            is_featured=True,
            store__is_visible=True
        ).select_related('store').prefetch_related('store__timings')

        store_status_map = {}

        for p in all_products:
            sid = p.store.id

            if sid not in store_status_map:
                try:
                    status = is_store_open_cached(p.store)
                except:
                    status = False

                store_status_map[sid] = status

        open_products = [
            p for p in all_products
            if store_status_map.get(p.store.id)
            and p.is_available_now()
        ]

        # 🔥 HERO PRIORITY SORT
        hero_products = sorted(
            [p for p in open_products if p.is_hero],
            key=lambda x: x.hero_priority
        )

        normal_products = [p for p in open_products if not p.is_hero]

        final_products = hero_products + normal_products

        product_ids = [p.id for p in final_products]

        cache.set(product_cache_key, product_ids, 30)
    # remove deleted product ids from cache
    valid_ids = list(
        Product.objects.filter(
            id__in=product_ids,
            store__is_visible=True
        ).values_list("id", flat=True)
    )

    product_ids = [pid for pid in product_ids if pid in valid_ids]
    # 🔥 FETCH PRODUCTS FROM IDS (ORDER SAFE)
    products_qs = Product.objects.filter(
        id__in=product_ids,
        store__is_visible=True
    ).select_related('store')

    products_ordered = sorted(
        products_qs,
        key=lambda x: product_ids.index(x.id)
    )

    paginator = Paginator(products_ordered, 12)
    featured_products = paginator.get_page(page)

    offer_sliders = OfferSlider.objects.filter(
        is_active=True
    ).order_by("priority")
    # inside your home view, where you build the context
    service_off = timezone.localdate() == date(2026, 10, 9)
    # =====================================================
    # FINAL RESPONSE
    # =====================================================
    return render(request, "home.html", {
        "categories": categories,
        "stores": stores,
        "offer_stores": offer_stores,
        "combos": combos,
        "featured_products": products_ordered[:10],
        "main_banner": main_banner,
        "popup_banner": popup_banner,
        "offer_sliders": offer_sliders,
        "featured_stores": featured_stores,
        "show_floating_cart": True,
        "service_off": service_off,
        
    })
# =====================================================
# STORES
# =====================================================
def all_stores(request):
    stores = Store.objects.filter(
        is_visible=True
    ).select_related('category')

    return render(
        request,
        'all_stores.html',
        {'stores': stores}
    )


def store_detail(request, store_id):

    cache_key = f"store_{store_id}"

    data = cache.get(cache_key)

    # =========================
    # CACHE MISS
    # =========================
    if not data:

        store = get_object_or_404(
            Store,
            id=store_id,
            is_visible=True
        )

        products = Product.objects.filter(store=store)\
            .select_related("category", "store")\
            .order_by('-id')

        bundles = Bundle.objects.filter(
            store=store,
            is_active=True
        )

        # ✅ STORE ONLY IDS
        cache_data = {
            "store_id": store.id,
            "product_ids": list(products.values_list("id", flat=True)),
            "bundle_ids": list(bundles.values_list("id", flat=True))
        }

        cache.set(cache_key, cache_data, 30)

        data = cache_data

    # =========================
    # REBUILD FROM CACHE
    # =========================
    store = get_object_or_404(
        Store,
        id=data["store_id"],
        is_visible=True
    )

    # =========================
    # SELECTED STORE CATEGORY
    # =========================

    category_id = request.GET.get("category")

    selected_category = None

    if category_id:
        try:
            selected_category = store.categories.filter(
                id=int(category_id)
            ).first()
        except (TypeError, ValueError):
            selected_category = None

    # Direct store visits use the primary category
    if not selected_category:
        selected_category = store.category

    # =========================
    # STARTING PRICE
    # =========================

    starting_products = Product.objects.filter(
        id__in=data["product_ids"],
        is_active=True,
        category=selected_category
    )

    starting_price = min(
        (p.customer_price for p in starting_products),
        default=None
    )

    # =========================
    # SUBCATEGORY NAVIGATION
    # =========================
    store_subcategories = (
        store.subcategories
        .filter(
            is_active=True,
            category=selected_category,
            products__store=store,
            products__is_active=True,
            products__category=selected_category
        )
        .distinct()
        .select_related("category")
        .order_by(
            "category__name",
            "priority",
            "name"
        )
    )

    selected_subcategory = request.GET.get("subcategory", "")

    # Validate the selected subcategory
    try:
        selected_subcategory_id = int(selected_subcategory)
    except (TypeError, ValueError):
        selected_subcategory_id = None
        selected_subcategory = ""

    if selected_subcategory_id:
        if store_subcategories.filter(
            id=selected_subcategory_id
        ).exists():
            selected_subcategory = str(selected_subcategory_id)
        else:
            selected_subcategory = ""
            selected_subcategory_id = None

    # Get the selected subcategory name for empty-state messages
    selected_subcategory_name = ""

    if selected_subcategory_id:
        selected_subcategory_name = (
            store_subcategories
            .filter(id=selected_subcategory_id)
            .values_list("name", flat=True)
            .first()
            or ""
        )


    # Selected food type: All, Veg, or Non-Veg
    selected_food_type = request.GET.get("food_type", "").upper()

    if selected_food_type not in ("VEG", "NON_VEG"):
        selected_food_type = ""

    # =========================
    # FILTER VALUES
    # =========================
    query = request.GET.get("q", "")
    min_price = request.GET.get("min_price")
    max_price = request.GET.get("max_price")
    sort = request.GET.get("sort")

    products = Product.objects.filter(
        id__in=data["product_ids"],
        is_active=True,
        category=selected_category
    ).select_related(
        "category",
        "store",
        "subcategory"
    )

    # Filter products by the selected subcategory
    if selected_subcategory_id:
        products = products.filter(
            subcategory_id=selected_subcategory_id
        )

    if selected_food_type:
        products = products.filter(food_type=selected_food_type)


    # =========================
    # SEARCH
    # =========================
    if query:
        products = products.filter(
            name__icontains=query
        )

    # =========================
    # PRICE FILTER & SORTING
    # Use customer_price instead of original price
    # =========================

    products = list(products)

    # Minimum price filter
    if min_price:
        try:
            min_value = Decimal(str(min_price))
            products = [
                p for p in products
                if p.customer_price >= min_value
            ]
        except (ValueError, TypeError):
            pass

    # Maximum price filter
    if max_price:
        try:
            max_value = Decimal(str(max_price))
            products = [
                p for p in products
                if p.customer_price <= max_value
            ]
        except (ValueError, TypeError):
            pass

    # Sorting
    if sort == "price_low":
        products.sort(key=lambda p: p.customer_price)

    elif sort == "price_high":
        products.sort(
            key=lambda p: p.customer_price,
            reverse=True
        )

    elif sort == "newest":
        products.sort(key=lambda p: p.id, reverse=True)

    else:
        products.sort(key=lambda p: p.id, reverse=True)

    # =========================
    # AVAILABLE / UNAVAILABLE PRODUCTS
    # =========================

    available_products = [
        p for p in products if p.is_available_now()
    ]

    unavailable_products = [
        p for p in products if not p.is_available_now()
    ]

    # =========================
    # VEG / NON-VEG GROUPS
    # Available products only
    # =========================

    veg_products = [
        p for p in available_products
        if p.food_type == "VEG"
    ]

    non_veg_products = [
        p for p in available_products
        if p.food_type == "NON_VEG"
    ]

    other_products = [
        p for p in available_products
        if not p.food_type
    ]

    bundles = Bundle.objects.filter(
        id__in=data["bundle_ids"],
        is_active=True
    )

    featured_products = [
        p for p in Product.objects.filter(
            store=store,
            category=selected_category,
            is_active=True,
            is_featured=True
        ).order_by("-id")
        if p.is_available_now()
    ][:10]


    # =========================
    # ACTIVE STORE OFFER + CART PROGRESS
    # =========================

    cart = request.session.get("cart", {
        "store_id": None,
        "items": {}
    })

    # Calculate subtotal only if cart belongs to this store
    subtotal = Decimal("0.00")

    if cart.get("store_id") == store.id:
        subtotal = get_cart_details(cart)

    # Calculate offer details using existing helper
    offer_details = get_store_offer_details(
        store,
        subtotal
    )

    store_offer = offer_details["store_offer"]

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return render(request, "partials/store_products.html", {
            "products": products,
            "unavailable_products": unavailable_products,
            "veg_products": veg_products,
            "non_veg_products": non_veg_products,
            "other_products": other_products,
            "selected_food_type": selected_food_type,
            "selected_subcategory_name": selected_subcategory_name,
        })

    return render(request, "store_detail.html", {
        "store": store,
        "subtotal": subtotal,
        **offer_details,
        "selected_category": selected_category,
        "featured_products": featured_products,
        "products": products,
        "unavailable_products": unavailable_products,
        "veg_products": veg_products,
        "non_veg_products": non_veg_products,
        "other_products": other_products,
        "bundles": bundles,
        "store_subcategories": store_subcategories,
        "selected_subcategory": selected_subcategory,
        "selected_food_type": selected_food_type,
        "selected_subcategory_name": selected_subcategory_name,
        "show_floating_cart": True,
        # FILTER VALUES
        "query": query,
        "selected_sort": sort,
        "min_price": min_price,
        "max_price": max_price,
        "starting_price": starting_price,
        "show_navbar": False,
        "simple_navbar": False,
        "show_floating_cart": True
    })

def add_bundle_to_cart(request, bundle_id):

    bundle = get_object_or_404(
        Bundle,
        id=bundle_id,
        is_active=True,
        store__is_visible=True
    )

    # ✅ ADD THIS
    if not is_store_open_cached(bundle.store):
        return JsonResponse({
            "success": False,
            "error": "Store is currently closed"
        })

    cart = request.session.get('cart', {
        'store_id': None,
        'items': {}
    })

    # Single store restriction
    if cart.get("store_id") and cart["store_id"] != bundle.store.id:

        return JsonResponse({
            "success": False,
            "different_store": True,
            "bundle_id": bundle.id,
            "is_bundle": True,
            "store_name": bundle.store.name
        })

    cart['store_id'] = bundle.store.id

    item_key = f"bundle_{bundle.id}"

    if item_key in cart['items']:
        cart['items'][item_key]['quantity'] += 1
    else:
        cart['items'][item_key] = {
            "bundle_id": bundle.id,
            "quantity": 1,
            "is_bundle": True
        }

    request.session['cart'] = cart
    request.session.modified = True

    cart_count = sum(item['quantity'] for item in cart['items'].values())


    return JsonResponse({
        "success": True,
        "cart_count": cart_count
    })

# =====================================================
# CATEGORY
# =====================================================
def category_detail(request, category_id):
    return redirect('category_stores', category_id=category_id)


from django.db.models import Min, Count

def category_stores(request, category_id):

    category = get_object_or_404(
        Category,
        id=category_id
    )

    from django.db.models import Min, Count, Q

    stores = list(
        Store.objects
        .filter(
            categories=category,
            is_visible=True
        )
        .annotate(
            min_price=Min(
                "product__price",
                filter=Q(
                    product__category=category,
                    product__is_active=True
                )
            ),
            total_products=Count(
                "product",
                filter=Q(
                    product__category=category,
                    product__is_active=True
                ),
                distinct=True
            )
        )
        .distinct()
    )

    # ---------------------------------
    # GET CUSTOMER LOCATION
    # ---------------------------------

    latitude = request.GET.get("latitude")
    longitude = request.GET.get("longitude")

    customer_location = None

    try:
        if latitude is not None and longitude is not None:

            latitude = float(latitude)
            longitude = float(longitude)

            if not (-90 <= latitude <= 90):
                raise ValueError("Invalid latitude")

            if not (-180 <= longitude <= 180):
                raise ValueError("Invalid longitude")

            customer_location = (latitude, longitude)

    except (TypeError, ValueError):
        customer_location = None

    # ---------------------------------
    # SORT STORES
    # ---------------------------------

    if customer_location:

        customer_lat, customer_lon = customer_location

        for store in stores:

            # Default priority 100 means unranked.
            if store.category_priority >= 100:

                if store.latitude is not None and store.longitude is not None:

                    store.customer_distance = calculate_distance(
                        customer_lat,
                        customer_lon,
                        store.latitude,
                        store.longitude
                    )

                else:
                    store.customer_distance = None

            else:
                store.customer_distance = None

        stores.sort(
            key=lambda store: (
                0 if store.category_priority < 100 else 1,

                store.category_priority
                if store.category_priority < 100
                else 0,

                store.customer_distance
                if store.customer_distance is not None
                else float("inf"),

                store.name.lower()
            )
        )

    else:

        # No customer location:
        # Preserve existing priority ordering.
        stores.sort(
            key=lambda store: (
                store.category_priority,
                store.name.lower()
            )
        )

    # ---------------------------------
    # RENDER PAGE
    # ---------------------------------

    return render(
        request,
        "category_stores.html",
        {
            "category": category,
            "stores": stores,
            "show_navbar": False,
            "show_floating_cart": False,
        }
    )


def category_products(request, category_id):

    category = get_object_or_404(Category, id=category_id)

    query = request.GET.get("q", "")
    store_filter = request.GET.get("store")
    min_price = request.GET.get("min_price")
    max_price = request.GET.get("max_price")
    sort = request.GET.get("sort")

    products = Product.objects.filter(
        category=category,
        store__categories=category,
        store__is_visible=True,
        is_active=True
    ).select_related(
        "store",
        "category",
        "subcategory"
    ).prefetch_related(
        "store__timings"
    )
    # 🔍 SEARCH
    if query:
        products = products.filter(name__icontains=query)

    # 🏪 STORE FILTER
    if store_filter:
        products = products.filter(store_id=store_filter)

    # 💰 PRICE FILTER
    if min_price:
        products = products.filter(price__gte=min_price)

    if max_price:
        products = products.filter(price__lte=max_price)

    # ↕ SORTING
    if sort == "price_low":
        products = products.order_by("price")
    elif sort == "price_high":
        products = products.order_by("-price")
    elif sort == "newest":
        products = products.order_by("-id")
    else:
        products = products.order_by("-id")

    # 🔥 STORE LIST FOR FILTER
    stores = Store.objects.filter(
        categories=category,
        is_visible=True,
        product__category=category
    ).distinct()

    return render(request, 'category_products.html', {
        'category': category,
        'products': products,
        'stores': stores,
        'query': query,
        'selected_store': store_filter,
        'selected_sort': sort,
        'min_price': min_price,
        'max_price': max_price,
        "show_floating_cart": True
    })


# =====================================================
# CART
# =====================================================
def add_to_cart(request, product_id):

    product = get_object_or_404(
        Product,
        id=product_id,
        is_active=True,
        store__is_visible=True
    )

    if not product.is_available_now():

        return JsonResponse({
            "success": False,
            "error": "Product unavailable at this time"
        })

    if not is_store_open_cached(product.store):
        return JsonResponse({
            "success": False,
            "error": "Store is currently closed"
        })
    cart = request.session.get('cart', {
        'store_id': None,
        'items': {}
    })

    # single store rule
    if cart.get("store_id") and cart["store_id"] != product.store.id:

        return JsonResponse({
            "success": False,
            "different_store": True,
            "store_name": product.store.name,
            "product_id": product.id
        })

    if not cart.get('store_id'):
        cart['store_id'] = product.store.id

    product_id = str(product.id)

    # 🔥 GET quantity from request
    try:
        qty = safe_qty(
            request.GET.get("qty", 1)
        )
    except:
        qty = 1

    if product_id in cart['items']:
        cart['items'][product_id]['quantity'] += qty
    else:

        cart['items'][product_id] = {
            'name': product.name,
            'quantity': qty,
        }

    request.session['cart'] = cart
    request.session.modified = True

    cart_count = sum(item['quantity'] for item in cart['items'].values())

    return JsonResponse({
        "success": True,
        "cart_count": cart_count
    })

def decrease_cart(request, product_id):

    cart = request.session.get('cart', {'store_id': None, 'items': {}})

    # --------- PRODUCT ---------
    if product_id.isdigit():

        if product_id in cart['items']:

            cart['items'][product_id]['quantity'] -= 1

            if cart['items'][product_id]['quantity'] <= 0:
                del cart['items'][product_id]

    # --------- BUNDLE ---------
    elif product_id.startswith("bundle_"):

        if product_id in cart['items']:

            cart['items'][product_id]['quantity'] -= 1

            if cart['items'][product_id]['quantity'] <= 0:
                del cart['items'][product_id]

    request.session['cart'] = cart
    request.session.modified = True

    cart_count = sum(
        item['quantity'] for item in cart['items'].values()
    )

    return JsonResponse({
        "success": True,
        "cart_count": cart_count
    })

def remove_from_cart(request, product_id):

    cart = request.session.get('cart', {
        'store_id': None,
        'items': {}
    })

    if not cart:
        return JsonResponse({"success": False})

    if product_id in cart['items']:
        del cart['items'][product_id]

    request.session['cart'] = cart
    request.session.modified = True

    cart_count = sum(
        item['quantity'] for item in cart['items'].values()
    )

    return JsonResponse({
        'success': True,
        'cart_count': cart_count
    })

def cross_sell_status(request):

    cart = request.session.get(
        "cart",
        {
            "store_id": None,
            "items": {}
        }
    )

    subtotal = get_cart_details(cart)

    threshold = Decimal("249")

    progress = 0

    if subtotal > 0:
        progress = min(
            100,
            (subtotal / threshold) * 100
        )

    return JsonResponse({
        "subtotal": float(subtotal),
        "remaining": float(
            max(Decimal("0"), threshold - subtotal)
        ),
        "progress": float(progress),
        "qualified": subtotal >= threshold
    })

def view_cart(request):

    try:

        cart = request.session.get('cart', {
            'store_id': None,
            'items': {}
        })

        items = []
        total_savings = Decimal(0)
        subtotal = Decimal(0)

        # =========================
        # PRELOAD DATA (OPTIMIZED)
        # =========================
        product_ids = [int(i) for i in cart['items'] if i.isdigit()]
        bundle_ids = [int(i.split("_")[1]) for i in cart['items'] if i.startswith("bundle_")]

        products_map = {
            p.id: p for p in Product.objects.filter(id__in=product_ids).select_related("store")
        }

        bundles_map = {
            b.id: b for b in Bundle.objects.filter(id__in=bundle_ids, is_active=True).select_related("store")
        }

        # =========================
        # STORE OPEN CACHE (🔥 FIX)
        # =========================
        store_status_map = {}

        cleaned_items = {}

        for item_id, item in cart["items"].items():

            # PRODUCT
            if item_id.isdigit():

                if int(item_id) not in products_map:
                    continue

            # BUNDLE
            elif item_id.startswith("bundle_"):

                try:

                    bundle_id = int(item_id.split("_")[1])

                except:
                    continue

                if bundle_id not in bundles_map:
                    continue

            else:
                continue

            cleaned_items[item_id] = {
                "quantity": safe_qty(
                    item.get("quantity", 1)
                )
            }

        cart["items"] = cleaned_items
        request.session["cart"] = cart
        request.session.modified = True


        # =========================
        # BUILD CART ITEMS
        # =========================
        for item_id, item in cart['items'].items():

            qty = safe_qty(item.get('quantity', 1))

            # ----------------------
            # PRODUCT
            # ----------------------
            if item_id.isdigit():

                product = products_map.get(int(item_id))
                if not product:
                    continue

                if product.store.id not in store_status_map:
                    store_status_map[product.store.id] = is_store_open_cached(product.store)

                if not store_status_map[product.store.id]:
                    continue

                original_price = product.price
                store_price = product.effective_store_price
                loka_extra = product.loka_extra
                final_price = product.customer_price

                line_total = final_price * qty
                subtotal += line_total

                # 🔥 SAVINGS CALCULATION
                # Store discount only — exclude LOKA Extra
                if product.discount_price is not None:
                    total_savings += (
                        product.loka_price - final_price
                    ) * qty



                items.append({
                    "key": item_id,
                    "product": product,
                    "name": product.name,
                    "quantity": qty,

                    # Customer-facing price
                    "price": final_price,
                    "customer_price": final_price,

                    # Internal pricing information
                    "store_price": store_price,
                    "loka_extra": loka_extra,

                    "subtotal": line_total
                })

            # ----------------------
            # BUNDLE
            # ----------------------
            elif item_id.startswith("bundle_"):

                bundle_id = int(item_id.split("_")[1])
                bundle = bundles_map.get(bundle_id)

                if not bundle:
                    continue

                if bundle.store.id not in store_status_map:
                    store_status_map[bundle.store.id] = is_store_open_cached(bundle.store)

                if not store_status_map[bundle.store.id]:
                    continue

                price = bundle.price
                line_total = price * qty
                # bundles no savings (optional future)

                subtotal += line_total

                items.append({
                    "key": item_id,
                    "product": None,
                    "name": bundle.name,
                    "quantity": qty,
                    "price": price,
                    "subtotal": line_total
                })

        # =========================
        # BUSINESS RULES
        # =========================
        remaining_to_149 = Decimal(149) - subtotal if subtotal < 149 else Decimal(0)
        cod_not_allowed = subtotal < 149
        remaining_to_free_delivery = Decimal(999) - subtotal if subtotal < 999 else Decimal(0)

        # =========================
        # CLEAN EMPTY CART
        # =========================
        if not items:
            request.session['cart'] = {
                'store_id': None,
                'items': {}
            }
            request.session.modified = True

        # 🔥 FREE DELIVERY PROGRESS
        MIN_ORDER = Decimal("99")
        FREE_DELIVERY = Decimal("999")

        if subtotal < MIN_ORDER:
            progress_percent = (subtotal / MIN_ORDER) * 100
            remaining_for_min_order = MIN_ORDER - subtotal
            remaining_amount = FREE_DELIVERY - subtotal

        else:
            progress_percent = (subtotal / FREE_DELIVERY) * 100
            if progress_percent > 100:
                progress_percent = 100

            remaining_for_min_order = Decimal("0")
            remaining_amount = max(Decimal("0"), FREE_DELIVERY - subtotal)


        cross_sell_threshold = Decimal("249")

        show_cross_sell = (
            subtotal >= Decimal("150")
            and subtotal < cross_sell_threshold
        )

        remaining_cross_sell = max(
            Decimal("0"),
            cross_sell_threshold - subtotal
        )

        cross_sell_progress = min(
            100,
            (subtotal / cross_sell_threshold) * 100
        )

        recommended_products = []

        if cart.get("store_id"):

            store = Store.objects.filter(
                id=cart["store_id"]
            ).first()

            if store:

                cart_product_ids = [
                    int(i)
                    for i in cart["items"]
                    if i.isdigit()
                ]

                recommended_products = (
                    Product.objects
                    .filter(
                        store=store,
                        is_active=True
                    )
                    .exclude(
                        id__in=cart_product_ids
                    )
                    .order_by("price")[:6]
                )

        customer_note = cart.get("customer_note", "")

        # =========================
        # STORE CART OFFER
        # =========================

        offer_details = {
            "store_offer": None,
            "offer_unlocked": False,
            "offer_discount": Decimal("0.00"),
            "offer_remaining": Decimal("0.00"),
            "offer_progress_percent": 0,
        }

        cart_store = None

        if cart.get("store_id"):

            cart_store = Store.objects.filter(
                id=cart["store_id"]
            ).first()

            if cart_store:
                offer_details = get_store_offer_details(
                    cart_store,
                    subtotal
                )

        offer_final_total = (
            subtotal - offer_details["offer_discount"]
        ).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP
        )

        # =========================
        # RESPONSE
        # =========================
        return render(request, 'cart_partial.html', {
            'items': items,
            'subtotal': subtotal,
            "offer_final_total": offer_final_total,
            **offer_details,
            'remaining_to_149': remaining_to_149,
            'cod_not_allowed': cod_not_allowed,
            'remaining_to_free_delivery': remaining_to_free_delivery,
            "show_floating_cart": False,
            'total_savings': total_savings,
            'remaining_amount': remaining_amount,
            'progress_percent': progress_percent,
            "show_cross_sell": show_cross_sell,
            "remaining_cross_sell": remaining_cross_sell,
            "cross_sell_progress": cross_sell_progress,
            "recommended_products": recommended_products,
            "remaining_for_min_order": remaining_for_min_order,
            'customer_note': customer_note,
        })
    except Exception as e:

            print("\n" + "=" * 80)
            print("🚨 VIEW_CART ERROR")
            print("=" * 80)

            print("SESSION CART:")
            print(request.session.get("cart"))

            print("\nERROR TYPE:")
            print(type(e).__name__)

            print("\nERROR:")
            print(str(e))

            print("\nTRACEBACK:")
            traceback.print_exc()

            print("=" * 80 + "\n")

            logger.exception("VIEW_CART FAILED")

            return HttpResponse(
                f"""
                <h2>VIEW_CART ERROR</h2>
                <p><strong>{type(e).__name__}</strong></p>
                <pre>{traceback.format_exc()}</pre>
                """,
                status=500
            )




# =====================================================
# CHECKOUT + OTP
# ==================================================from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.db import transaction
from decimal import Decimal
import random
import re
import copy
from datetime import timedelta
def checkout(request):

    # -------------------------
    # CLEAN OLD PENDING ORDERS
    # -------------------------
    PendingOrder.objects.filter(
        created_at__lt=timezone.now() - timedelta(days=7)
    ).delete()

    cart = request.session.get('cart', {'store_id': None, 'items': {}})

    if not cart.get('items'):
        return redirect('home')

    # -------------------------
    # PRELOAD PRODUCTS & BUNDLES (ONE QUERY)
    # -------------------------
    product_ids = [int(i) for i in cart['items'] if i.isdigit()]
    bundle_ids = [int(i.split("_")[1]) for i in cart['items'] if i.startswith("bundle_")]

    products_map = {
    p.id: p for p in Product.objects.filter(
            id__in=product_ids,
            store__is_visible=True
        )
    }

    bundles_map = {
        b.id: b for b in Bundle.objects.filter(
            id__in=bundle_ids,
            is_active=True,
            store__is_visible=True
        )
    }

    # -------------------------
    # STORE VALIDATION
    # -------------------------
    store_ids = set()

    for item_id in cart['items']:

        if item_id.isdigit():
            product = products_map.get(int(item_id))
            if product:
                store_ids.add(product.store.id)

        elif item_id.startswith("bundle_"):
            bundle = bundles_map.get(int(item_id.split("_")[1]))
            if bundle:
                store_ids.add(bundle.store.id)

    if len(store_ids) != 1:
        return render(request, 'checkout.html', {
            "error": "Cart contains items from multiple stores",
            "show_floating_cart": False
        })

    if not store_ids:

        context["error"] = "Cart is empty"

        return render(request, "checkout.html", context)

    store_id = list(store_ids)[0]
    store = get_object_or_404(
        Store,
        id=store_id,
        is_visible=True
    )
    # -------------------------
    # BUILD CART ITEMS
    # -------------------------
    items = []

    for item_id, item in cart['items'].items():

        qty = safe_qty(item.get("quantity", 1))

        # PRODUCT
        if item_id.isdigit():

            product = products_map.get(int(item_id))

            if not product:
                continue

            store_price = product.effective_store_price
            loka_extra = product.loka_extra
            customer_price = product.customer_price

            items.append({
                "name": product.name,
                "price": customer_price,
                "loka_price": product.loka_price,
                "store_price": store_price,
                "loka_extra": loka_extra,
                "original_price": product.price,

                "discount_amount": (
                    product.loka_price - customer_price
                ),

                "quantity": qty,
                "subtotal": customer_price * qty,
            })

        # BUNDLE
        elif item_id.startswith("bundle_"):

            bundle = bundles_map.get(int(item_id.split("_")[1]))

            if not bundle:
                continue

            items.append({
                "name": bundle.name,
                "price": bundle.price,
                "quantity": qty,
                "subtotal": bundle.price * qty
            })

    context = {
        "cart": cart,
        "store": store,
        "items": items,
        "show_floating_cart": False,
        "show_navbar": False,
        "simple_navbar": False,
    }

    # -------------------------
    # CUSTOMER SAVED ADDRESSES
    # -------------------------
    customer = get_logged_in_customer(request)

    saved_addresses = list(
        CustomerAddress.objects
        .filter(
            customer=customer,
            latitude__isnull=False,
            longitude__isnull=False,
        )
        .order_by("-is_default", "-updated_at")[:2]
    ) if customer else []

    edit_address = None
    edit_param = request.GET.get("edit", "")
    if edit_param.isdigit():
        edit_address = next(
            (a for a in saved_addresses if a.id == int(edit_param)), None
        )

    if saved_addresses and not edit_address and not request.GET.get("new"):
        checkout_mode = "compact"
    else:
        checkout_mode = "full"

    context["saved_addresses"] = saved_addresses
    context["edit_address"] = edit_address
    context["checkout_mode"] = checkout_mode
    # -------------------------
    # STORE OPEN CHECK
    # -------------------------
    if not is_store_open_cached(store):
        context["error"] = f"{store.name} is currently closed"
        return render(request, "checkout.html", context)

    # -------------------------
    # SAFE SUBTOTAL (🔥 FIXED)
    # -------------------------
    subtotal = get_cart_details(cart)

    # =========================
    # 🔥 VALIDATE CART AGAIN
    # =========================
    validated_subtotal = get_cart_details(cart)

    if validated_subtotal <= 0:

        request.session["cart"] = {
            "store_id": None,
            "items": {}
        }

        request.session.modified = True

        context["error"] = "Invalid cart"

        return render(request, "checkout.html", context)

    subtotal = validated_subtotal

    # -------------------------
    # UPI ONLY CHECK
    # -------------------------
    upi_only_required = False

    for item_id in cart['items']:

        if item_id.isdigit():
            product = products_map.get(int(item_id))
            if product and product.upi_only:
                upi_only_required = True

        elif item_id.startswith("bundle_"):
            bundle = bundles_map.get(int(item_id.split("_")[1]))
            if bundle:
                for item in bundle.items.all():
                    if item.product.upi_only:
                        upi_only_required = True
                        break

    handling_fee = Decimal(5) if subtotal < 100 else Decimal(9)

    # =========================
    # STORE CART OFFER
    # =========================

    offer_details = get_store_offer_details(
        store,
        subtotal
    )

    free_delivery_order = (
        is_global_free_delivery_active()
    )

    customer_phone = request.session.get("customer_phone")

    if customer_phone:

        delivered_orders = Order.objects.filter(
            phone=customer_phone,
            status="DELIVERED",
            created_at__date__gte=JOURNEY_START_DATE
        ).count()

        next_order_number = delivered_orders + 1

        if next_order_number in (5, 10):
            free_delivery_order = True

    # -------------------------
    # LOKA MONEY ACCOUNT
    # -------------------------
    loka_money_used = Decimal("0.00")
    loka_account = None

    customer = get_logged_in_customer(request)

    if customer:
        loka_account = (
            LokaMoneyAccount.objects
            .filter(customer=customer)
            .first()
        )

    context.update({
        "subtotal": subtotal,
        **offer_details,
        "handling_fee": handling_fee,
        "upi_only_required": upi_only_required,
        "free_delivery_order": free_delivery_order,
        "loka_money_balance": (
            loka_account.balance
            if loka_account
            else Decimal("0.00")
        ),
        "loka_money_used": loka_money_used,
    })

    # ---------------------------------
    # STORE TO SAVED ADDRESS DISTANCE
    # ---------------------------------
    for addr in saved_addresses:

        addr_distance = get_store_delivery_distance(
            store,
            addr.latitude,
            addr.longitude
        )

        addr.delivery_distance = addr_distance

        if addr_distance is not None:
            addr.delivery_fee = get_delivery_fee(
                addr_distance,
                subtotal,
                (
                    is_global_free_delivery_active()
                    or is_free_delivery_for(addr.phone)
                )
            )
        else:
            addr.delivery_fee = None

        initial_addr = (
            saved_addresses[0]
            if (saved_addresses and checkout_mode == "compact")
            else None
        )
        context["initial_delivery_fee"] = getattr(initial_addr, "delivery_fee", None)
        context["initial_distance"] = getattr(initial_addr, "delivery_distance", None)

    # =========================
    # POST LOGIC
    # =========================
    if request.method == "POST":
        try:

            name = request.POST.get("name")
            phone = request.POST.get("phone", "").strip()
            confirm_phone = request.POST.get("confirm_phone") == "on"
            address = request.POST.get("address")
            payment = request.POST.get("payment")
            latitude = request.POST.get("latitude")
            longitude = request.POST.get("longitude")
            coupon_code = request.POST.get("coupon_code")

            # -------------------------
            # VALIDATE SAVED ADDRESS
            # -------------------------
            saved_address_id = request.POST.get("saved_address_id")
            selected_saved_address = None

            if saved_address_id and saved_address_id.isdigit():

                if not customer:
                    context["error"] = "Please login to use a saved address."
                    return render(request, "checkout.html", context)

                selected_saved_address = CustomerAddress.objects.filter(
                    id=int(saved_address_id),
                    customer=customer
                ).first()

                if not selected_saved_address:
                    context["error"] = "Invalid saved address. Please select again."
                    return render(request, "checkout.html", context)

                # Use trusted values from the database.
                name = selected_saved_address.full_name
                phone = selected_saved_address.phone
                address = selected_saved_address.address
                latitude = selected_saved_address.latitude
                longitude = selected_saved_address.longitude

            edit_address_id = None
            posted_edit_id = request.POST.get("edit_address_id", "")
            if customer and posted_edit_id.isdigit():
                owned = CustomerAddress.objects.filter(
                    id=int(posted_edit_id), customer=customer
                ).first()
                if owned:
                    edit_address_id = owned.id

            # -------------------------
            # DELIVERY LOCATION CONFIRMATION
            # -------------------------
            delivery_location_confirmed = (
                request.POST.get("delivery_location_confirmed") == "true"
            )

            if not selected_saved_address and not delivery_location_confirmed:
                context["error"] = (
                    "Please confirm your delivery location before placing your order."
                )
                return render(request, "checkout.html", context)
            
            customer_note = cart.get("customer_note", "").strip()
            # -------------------------
            # LOKA MONEY
            # -------------------------
            use_loka_money = (
                request.POST.get("use_loka_money") == "on"
            )

            loka_money_used = Decimal("0.00")
            loka_account = None

            if use_loka_money:

                if subtotal < Decimal("199"):
                    context["error"] = (
                        "LOKA Money can be used only on orders "
                        "of ₹199 or more."
                    )
                    return render(
                        request,
                        "checkout.html",
                        context
                    )

                customer = get_logged_in_customer(request)

                if not customer:
                    context["error"] = (
                        "Please login to use LOKA Money."
                    )
                    return render(
                        request,
                        "checkout.html",
                        context
                    )

                if customer.phone != phone:
                    context["error"] = (
                        "Please use your registered mobile number "
                        "to use LOKA Money."
                    )
                    return render(
                        request,
                        "checkout.html",
                        context
                    )

                
                loka_account = (
                    LokaMoneyAccount.objects
                    .filter(customer=customer)
                    .first()
                )

                if loka_account:
                    loka_money_used = min(
                        loka_account.balance,
                        Decimal("15.00")
                    )
                # -----------------------------------
                # SERVER-SIDE LOKA MONEY LIMIT
                # -----------------------------------
                if loka_money_used > Decimal("15.00"):
                    loka_money_used = Decimal("15.00")

                if loka_account and loka_money_used > loka_account.balance:
                    loka_money_used = loka_account.balance

                if loka_money_used < Decimal("0.00"):
                    loka_money_used = Decimal("0.00")

            customer_note = customer_note[:500]

            # -------------------------
            # VALIDATIONS
            # -------------------------
            if not re.match(r'^[6-9]\d{9}$', phone):
                context["error"] = "Invalid phone number"
                return render(request, "checkout.html", context)


            if not confirm_phone:
                context["error"] = "Please confirm mobile number"
                return render(request, "checkout.html", context)

            if not payment:
                context["error"] = "Select payment method"
                return render(request, "checkout.html", context)

            if upi_only_required and payment == "COD":
                context["error"] = "Only UPI allowed for selected items"
                return render(request, "checkout.html", context)


            if not latitude or not longitude:
                context["error"] = "Select delivery location"
                return render(request, "checkout.html", context)

            try:

                latitude = float(latitude)
                longitude = float(longitude)

            except:

                context["error"] = "Invalid location"

                return render(request, "checkout.html", context)

            # -------------------------
            # DELIVERY CALCULATION
            # STORE TO CUSTOMER
            # -------------------------
            distance = get_store_delivery_distance(
                store,
                latitude,
                longitude
            )

            if distance is None:
                context["error"] = "Unable to calculate delivery distance. Please try again."
                return render(request, "checkout.html", context)

            if distance > 10:
                context["error"] = "Delivery not available for this location."
                return render(request, "checkout.html", context)

            # -------------------------
            # FREE DELIVERY LOGIC
            # -------------------------

            delivered_orders = Order.objects.filter(
                phone=phone,
                status="DELIVERED",
                created_at__date__gte=JOURNEY_START_DATE
            ).count()

            # 1st order OR every 5th order
            next_order_number = delivered_orders + 1

            is_free_delivery_order = (
                is_global_free_delivery_active()
                or next_order_number in (5, 10)
            )

            delivery_fee = get_delivery_fee(
                distance,
                subtotal,
                is_free_delivery_order
            )

            # -------------------------
            # COUPON
            # -------------------------

            discount = Decimal("0")

            if subtotal < 149 and payment == "COD":

                context["error"] = "COD not allowed below ₹149"

                return render(request, "checkout.html", context)

            coupon = None

            if coupon_code:

                try:

                    coupon = Coupon.objects.get(
                        code=coupon_code.strip().upper(),
                        is_active=True
                    )

                    # -----------------------------------
                    # CUSTOMER-SPECIFIC COUPON CHECK
                    # -----------------------------------

                    if coupon.customer:

                        if coupon.customer.phone != phone:

                            context["error"] = (
                                "This coupon is not available for your account."
                            )

                            return render(
                                request,
                                "checkout.html",
                                context
                            )

                    # -----------------------------------
                    # COUPON USAGE LIMIT
                    # -----------------------------------

                    if coupon.used_count >= coupon.usage_limit:

                        context["error"] = "Coupon fully used"

                        return render(
                            request,
                            "checkout.html",
                            context
                        )

                    # -----------------------------------
                    # CHECK IF CUSTOMER ALREADY USED IT
                    # -----------------------------------

                    already_used = CouponUsage.objects.filter(
                        coupon=coupon,
                        phone=phone
                    ).exists()

                    if already_used:

                        context["error"] = "Coupon already used"

                        return render(
                            request,
                            "checkout.html",
                            context
                        )

                    # -----------------------------------
                    # MINIMUM ORDER VALUE
                    # -----------------------------------

                    if subtotal < coupon.min_order_value:

                        context["error"] = (
                            f"Minimum order ₹{coupon.min_order_value} "
                            "required for this coupon."
                        )

                        return render(
                            request,
                            "checkout.html",
                            context
                        )

                    # -----------------------------------
                    # COUPON VALIDITY
                    # -----------------------------------

                    now = timezone.now()

                    if now < coupon.valid_from:

                        context["error"] = "This coupon is not active yet."

                        return render(
                            request,
                            "checkout.html",
                            context
                        )

                    if now > coupon.valid_to:

                        context["error"] = "This coupon has expired."

                        return render(
                            request,
                            "checkout.html",
                            context
                        )

                    # -----------------------------------
                    # CALCULATE COUPON DISCOUNT
                    # -----------------------------------

                    if coupon.discount_type == "PERCENT":

                        discount = (
                            subtotal *
                            Decimal(str(coupon.discount_value))
                        ) / Decimal("100")

                        # Apply maximum discount cap
                        if coupon.max_discount:

                            discount = min(
                                discount,
                                Decimal(str(coupon.max_discount))
                            )

                    elif coupon.discount_type == "FLAT":

                        discount = Decimal(
                            str(coupon.discount_value)
                        )

                    else:

                        context["error"] = "Invalid coupon discount type."

                        return render(
                            request,
                            "checkout.html",
                            context
                        )

                    # -----------------------------------
                    # SAFETY
                    # -----------------------------------

                    if discount > subtotal:

                        discount = subtotal

                except Coupon.DoesNotExist:

                    context["error"] = "Invalid coupon"

                    return render(
                        request,
                        "checkout.html",
                        context
                    )

            # =====================================
            # STORE OFFER VS COUPON
            # ONLY ONE DISCOUNT PER ORDER
            # =====================================

            store_offer_discount = Decimal("0.00")

            current_offer_details = get_store_offer_details(
                store,
                subtotal
            )

            available_offer_discount = (
                current_offer_details["offer_discount"]
            )

            # Prevent over-discounting
            discount = min(discount, subtotal)

            # Compare coupon and store offer
            if available_offer_discount > discount:

                # Store offer gives higher discount
                store_offer_discount = available_offer_discount

                # Coupon is not applied
                discount = Decimal("0.00")
                coupon = None
                coupon_code = None

            else:

                # Coupon gives equal or higher discount
                store_offer_discount = Decimal("0.00")

            # Only one discount is applied
            applied_discount = max(
                discount,
                store_offer_discount
            )

            # FINAL SUBTOTAL AFTER DISCOUNT
            final_subtotal = (
                subtotal - applied_discount
            )

            # TOTAL BEFORE LOKA MONEY
            total_before_loka_money = (
                final_subtotal
                + delivery_fee
                + handling_fee
            ).quantize(
                Decimal("1"),
                rounding=ROUND_HALF_UP
            )

            # -------------------------
            # APPLY LOKA MONEY
            # -------------------------
            if loka_money_used > total_before_loka_money:
                loka_money_used = total_before_loka_money

            total = (
                total_before_loka_money
                - loka_money_used
            ).quantize(
                Decimal("1"),
                rounding=ROUND_HALF_UP
            )
            print("========== CHECKOUT DEBUG ==========")
            print("COUPON CODE:", coupon_code)
            print("DISCOUNT:", discount)
            print("DELIVERY:", delivery_fee)
            print("FINAL TOTAL:", total)
            print("====================================")

            # ===================================
            # SAVE CHECKOUT LEAD
            # ===================================

            if phone:

                lead, created = CheckoutLead.objects.get_or_create(
                    phone=phone,
                    defaults={
                        "name": name,
                        "address": address,
                        "last_cart_value": total,
                        "last_payment_method": payment,
                        "last_store": store
                    }
                )

                if not created:

                    lead.name = name
                    lead.address = address
                    lead.last_cart_value = total
                    lead.last_payment_method = payment
                    lead.last_store = store
                    lead.checkout_attempts += 1

                    lead.save()

            # Prevent negative total
            if total < 0:
                total = Decimal(0)
            # =========================
            # COD FLOW
            # =========================
            if payment == "COD":

                with transaction.atomic():



                    order = Order.objects.create(
                        store=store,
                        commission_percent=store.commission_percent,
                        customer_name=name,
                        phone=phone,
                        address=address,
                        customer_note=customer_note,
                        latitude=latitude,
                        longitude=longitude,
                        subtotal=subtotal,
                        delivery_fee=delivery_fee,
                        handling_fee=handling_fee,
                        discount=discount,
                        store_offer_discount=store_offer_discount,
                        loka_money_used=loka_money_used,
                        final_subtotal=final_subtotal,
                        total_before_loka_money=total_before_loka_money,
                        coupon_code=coupon_code,
                        total=total,
                        payment_method="COD",
                        status="REQUEST_SUBMITTED"
                    )

                    

                    transaction.on_commit(
                        lambda: notify_store_partner_new_order(order)
                    )

                    transaction.on_commit(
                        lambda: dispatch_order_to_next_rider(order)
                    )

                    # -----------------------------------
                    # DEDUCT LOKA MONEY — COD
                    # -----------------------------------
                    if loka_money_used > Decimal("0.00"):
                        customer = get_logged_in_customer(request)

                        if not customer:
                            raise ValueError(
                                "Customer session required for LOKA Money."
                            )

                        debit_loka_money(
                            customer=customer,
                            amount=loka_money_used,
                            order=order
                        )
                    request.session["customer_phone"] = phone

                    for item_id, item in cart["items"].items():
                        qty = safe_qty(item.get("quantity", 1))

                        if item_id.isdigit():

                            product = products_map.get(int(item_id))
                            if product:
                                store_price = product.effective_store_price
                                loka_extra = product.loka_extra
                                customer_price = product.customer_price

                                OrderItem.objects.create(
                                    order=order,
                                    product=product,
                                    quantity=qty,

                                    # Actual amount customer pays
                                    price=customer_price,

                                    # Original store selling price after store discount
                                    store_price=store_price,

                                    # LOKA Extra
                                    loka_extra=loka_extra,

                                    # Original store price
                                    original_price=product.price,

                                    # Discount applied to LOKA price
                                    discount_amount=(
                                        product.loka_price - customer_price
                                    )
                                )

                        elif item_id.startswith("bundle_"):
                            bundle = bundles_map.get(int(item_id.split("_")[1]))
                            if bundle:
                                OrderItem.objects.create(
                                    order=order,

                                    # bundle
                                    bundle=bundle,
                                    bundle_name=bundle.name,

                                    # no product
                                    product=None,

                                    quantity=qty,

                                    # customer paid
                                    price=bundle.price,

                                    # same as selling price
                                    original_price=bundle.price,

                                    # no discount
                                    discount_amount=0
                                )

                    order.total_loka_extra = calculate_order_loka_extra(order)

                    order.save(update_fields=[
                        "total_loka_extra"
                    ])

                    

                    if customer and not selected_saved_address and order.items.exists():
                        save_customer_delivery_address(
                            customer=customer,
                            name=name, phone=phone, address=address,
                            latitude=latitude, longitude=longitude,
                            edit_address_id=edit_address_id,
                        )

                # CUSTOMER FUNNEL: RECORD SUCCESSFUL COD ORDER
                record_order_placed_activity(order)

                request.session["cart"] = {"store_id": None, "items": {}}

                request.session["cart"] = {"store_id": None, "items": {}}
                if coupon:

                    CouponUsage.objects.get_or_create(
                        coupon=coupon,
                        phone=phone
                    )

                    coupon.used_count = F("used_count") + 1

                    coupon.save(update_fields=["used_count"])
                return redirect("order_success", order_id=order.id)


            # =========================
            # 🔵 UPI FLOW
            # =========================
            if payment == "UPI":

                import razorpay

                import copy

                # -----------------------------------
                # SAFE JSON DATA
                # -----------------------------------
                def convert_decimals(obj):

                    if isinstance(obj, Decimal):
                        return float(obj)

                    if isinstance(obj, dict):
                        return {
                            k: convert_decimals(v)
                            for k, v in obj.items()
                        }

                    if isinstance(obj, list):
                        return [
                            convert_decimals(i)
                            for i in obj
                        ]

                    return obj


                # -----------------------------------
                # CREATE COMPLETE PRICE SNAPSHOT
                # FOR UPI ORDER
                # -----------------------------------

                cart_snapshot = copy.deepcopy(cart)

                for item_id, cart_item in cart_snapshot["items"].items():

                    qty = safe_qty(
                        cart_item.get("quantity", 1)
                    )

                    # -------------------------
                    # PRODUCT
                    # -------------------------

                    if item_id.isdigit():

                        product = products_map.get(
                            int(item_id)
                        )

                        if not product:
                            continue

                        store_price = product.effective_store_price
                        loka_extra = product.loka_extra
                        customer_price = product.customer_price

                        cart_item["price"] = customer_price
                        cart_item["loka_price"] = product.loka_price
                        cart_item["store_price"] = store_price
                        cart_item["loka_extra"] = loka_extra
                        cart_item["original_price"] = product.price

                        cart_item["discount_amount"] = (
                            product.loka_price - customer_price
                        )

                    # -------------------------
                    # BUNDLE
                    # -------------------------

                    elif item_id.startswith("bundle_"):

                        bundle = bundles_map.get(
                            int(item_id.split("_")[1])
                        )

                        if not bundle:
                            continue

                        cart_item["price"] = bundle.price
                        cart_item["store_price"] = bundle.price
                        cart_item["loka_extra"] = Decimal("0")
                        cart_item["original_price"] = bundle.price
                        cart_item["discount_amount"] = Decimal("0")


                # Convert Decimal values to JSON-safe values

                safe_cart = convert_decimals(
                    cart_snapshot
                )

                safe_cart["address_edit_id"] = edit_address_id
                safe_cart["used_saved_address"] = bool(selected_saved_address)

                safe_items = convert_decimals(
                    copy.deepcopy(items)
                )

                # =====================================
                # CALCULATE TOTAL LOKA EXTRA
                # =====================================

                total_loka_extra = Decimal("0.00")

                for item_id, cart_item in cart_snapshot["items"].items():

                    quantity = safe_qty(
                        cart_item.get("quantity", 1)
                    )

                    item_extra = Decimal(
                        str(cart_item.get("loka_extra", 0))
                    )

                    total_loka_extra += item_extra * quantity

                total_loka_extra = total_loka_extra.quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP
                )

                # ALWAYS CREATE NEW PENDING ORDER
                pending = PendingOrder.objects.create(
                    store_id=store_id,
                    commission_percent=store.commission_percent,

                    customer_name=name,
                    phone=phone,
                    address=address,
                    customer=customer,

                    customer_note=customer_note,

                    latitude=latitude,
                    longitude=longitude,

                    subtotal=subtotal,
                    delivery_fee=delivery_fee,
                    handling_fee=handling_fee,
                    discount=discount,
                    store_offer_discount=store_offer_discount,
                    loka_money_used=loka_money_used,

                    coupon_code=coupon_code,
                    total=total,

                    final_subtotal=final_subtotal,
                    total_before_loka_money=total_before_loka_money,
                    total_loka_extra=total_loka_extra,

                    payment_method="UPI",

                    cart_data=safe_cart,

                    items_snapshot=safe_items,

                    otp_expiry=timezone.now() + timedelta(minutes=5),
                    payment_token_expires_at=timezone.now() + timedelta(minutes=15),
                )

                # SAVE NEW SESSION
                request.session["pending_id"] = pending.id
                request.session.modified = True

                client = razorpay.Client(auth=(
                        settings.RAZORPAY_KEY_ID,
                        settings.RAZORPAY_KEY_SECRET
                    ))

                amount_paise = to_paise(total)
                print("====== PAYMENT DEBUG ======")
                print("SUBTOTAL:", subtotal)
                print("DELIVERY:", delivery_fee)
                print("HANDLING:", handling_fee)
                print("DISCOUNT:", discount)
                print("FINAL TOTAL:", total)
                print("AMOUNT PAISE:", amount_paise)
                print("===========================")

                # 🔥 ALWAYS CREATE NEW ORDER (DO NOT REUSE)
                print("RAZORPAY AMOUNT:", amount_paise)

                razorpay_order = client.order.create({
                    "amount": amount_paise,
                    "currency": "INR",
                    "payment_capture": 1
                })

                razorpay_order_id = razorpay_order["id"]
                pending.razorpay_order_id = razorpay_order_id
                pending.cart_data = safe_cart

                pending.save(
                    update_fields=[
                        "razorpay_order_id",
                        "cart_data"
                    ]
                )

                # optional (just for debugging / reference)
                request.session["razorpay_order_id"] = razorpay_order_id
                request.session["razorpay_amount"] = amount_paise

                logger.info("=========== CHECKOUT DEBUG ===========")
                logger.info(f"TOTAL: {total}")
                logger.info(f"AMOUNT_PAISE: {amount_paise}")
                logger.info(f"RAZORPAY_ORDER_ID: {razorpay_order_id}")
                logger.info(f"PENDING_ID: {pending.id}")
                logger.info("=====================================")

                request.session["customer_phone"] = phone
                from django.urls import reverse

                upi_url = reverse("upi_payment")

                import time

                return redirect(
                    f"{upi_url}"
                    f"?amount={amount_paise}"
                    f"&order_id={razorpay_order_id}"
                    f"&display_amount={float(total)}"
                    f"&name={name}"
                    f"&phone={phone}"
                    f"&pending_id={pending.id}"
                    f"&payment_token={pending.payment_token}"
                    f"&t={int(time.time())}"
                )

            request.session["cart"] = {"store_id": None, "items": {}}

            return redirect("order_success", order_id=order.id)

        except Exception as e:
            logger.error(f"CHECKOUT ERROR: {e}", exc_info=True)
            context["error"] = "Something went wrong"
            return render(request, "checkout.html", context)

    return render(request, "checkout.html", context)

@csrf_exempt
def save_checkout_lead(request):

    if request.method == "POST":

        try:

            data = json.loads(request.body)

            name = data.get("name", "")
            phone = data.get("phone", "").strip()
            address = data.get("address", "")
            payment = data.get("payment", "")
            total = data.get("total", 0)
            store_id = data.get("store_id")

            # VALID PHONE
            if not re.match(r'^[6-9]\d{9}$', phone):

                return JsonResponse({
                    "success": False
                })

            store = None

            if store_id:

                store = Store.objects.filter(
                    id=store_id
                ).first()

            lead, created = CheckoutLead.objects.get_or_create(

                phone=phone,

                defaults={

                    "name": name,
                    "address": address,
                    "last_cart_value": total,
                    "last_payment_method": payment,
                    "last_store": store

                }
            )

            if not created:

                lead.name = name
                lead.address = address
                lead.last_cart_value = total
                lead.last_payment_method = payment
                lead.last_store = store

                lead.checkout_attempts += 1

                lead.save()

            print("✅ AUTO LEAD SAVED:", phone)

            return JsonResponse({
                "success": True
            })

        except Exception as e:

            print("❌ AUTO SAVE ERROR:", e)

            return JsonResponse({
                "success": False
            })

    return JsonResponse({
        "success": False
    })


@csrf_exempt
def razorpay_webhook(request):

    if request.method != "POST":
        return HttpResponse(status=400)

    body = request.body

    received_signature = request.headers.get(
        "X-Razorpay-Signature"
    )

    client = razorpay.Client(
        auth=(
            settings.RAZORPAY_KEY_ID,
            settings.RAZORPAY_KEY_SECRET
        )
    )

    # -----------------------------------
    # VERIFY SIGNATURE
    # -----------------------------------
    try:

        client.utility.verify_webhook_signature(
            body.decode(),
            received_signature,
            settings.RAZORPAY_WEBHOOK_SECRET
        )

    except Exception as e:

        logger.error(f"Webhook verification failed: {e}")

        return HttpResponse(status=400)

    payload = json.loads(body)

    event = payload.get("event")

    # -----------------------------------
    # ONLY SUCCESS PAYMENT
    # -----------------------------------
    if event != "payment.captured":
        return HttpResponse(status=200)

    payment = payload["payload"]["payment"]["entity"]

    razorpay_payment_id = payment["id"]

    razorpay_order_id = payment["order_id"]

    logger.info(f"Webhook received: {razorpay_payment_id}")

    try:

        with transaction.atomic():

            # -----------------------------------
            # FIND PENDING
            # -----------------------------------
            pending = PendingOrder.objects.select_for_update().filter(
                razorpay_order_id=razorpay_order_id
            ).first()

            if not pending:

                logger.warning("Pending order missing")

                return HttpResponse(status=200)

            # -----------------------------------
            # ALREADY COMPLETED
            # -----------------------------------
            if pending.is_completed:

                logger.warning("Pending already completed")

                return HttpResponse(status=200)

            # -----------------------------------
            # DUPLICATE PAYMENT CHECK
            # -----------------------------------
            existing_order = Order.objects.filter(
                payment_id=razorpay_payment_id
            ).first()

            if existing_order:

                logger.warning("Duplicate webhook")

                return HttpResponse(status=200)

            # -----------------------------------
            # CREATE ORDER
            # -----------------------------------
            order = Order.objects.create(
                store_id=pending.store_id,
                commission_percent=pending.commission_percent,
                customer_name=pending.customer_name,
                phone=pending.phone,
                address=pending.address,
                customer_note=pending.customer_note,
                latitude=pending.latitude,
                longitude=pending.longitude,
                subtotal=pending.subtotal,
                delivery_fee=pending.delivery_fee,
                handling_fee=pending.handling_fee,
                discount=pending.discount,
                store_offer_discount=pending.store_offer_discount,
                loka_money_used=pending.loka_money_used,
                coupon_code=pending.coupon_code,
                total=pending.total,
                final_subtotal=pending.final_subtotal,
                total_before_loka_money=pending.total_before_loka_money,
                total_loka_extra=pending.total_loka_extra,
                payment_method="UPI",
                payment_id=razorpay_payment_id,
                status="REQUEST_SUBMITTED"
            )
            transaction.on_commit(
                lambda: notify_store_partner_new_order(order)
            )

            transaction.on_commit(
                lambda: dispatch_order_to_next_rider(order)
            )

            # -----------------------------------
            # RECORD COUPON USAGE — UPI
            # -----------------------------------
            if pending.coupon_code:
                used_coupon = Coupon.objects.filter(
                    code=pending.coupon_code.strip().upper()
                ).first()

                if used_coupon:
                    _, usage_created = CouponUsage.objects.get_or_create(
                        coupon=used_coupon,
                        phone=pending.phone
                    )

                    if usage_created:
                        Coupon.objects.filter(
                            pk=used_coupon.pk
                        ).update(
                            used_count=F("used_count") + 1
                        )

            # -----------------------------------
            # DEDUCT LOKA MONEY — SUCCESSFUL UPI
            # -----------------------------------
            if pending.loka_money_used > Decimal("0.00"):

                customer = Customer.objects.filter(
                    phone=pending.phone,
                    is_active=True
                ).first()

                if not customer:
                    raise ValueError(
                        "Customer account not found for LOKA Money."
                    )

                debit_loka_money(
                    customer=customer,
                    amount=pending.loka_money_used,
                    order=order
                )

            # -----------------------------------
            # CREATE ORDER ITEMS
            # -----------------------------------
            cart_data = pending.cart_data

            product_ids = [
                int(i)
                for i in cart_data["items"]
                if i.isdigit()
            ]

            bundle_ids = [
                int(i.split("_")[1])
                for i in cart_data["items"]
                if i.startswith("bundle_")
            ]

            products_map = {
                p.id: p
                for p in Product.objects.filter(
                    id__in=product_ids
                )
            }

            bundles_map = {
                b.id: b
                for b in Bundle.objects.filter(
                    id__in=bundle_ids
                )
            }

            for item_id, item in cart_data["items"].items():

                qty = safe_qty(item.get("quantity", 1))

                # PRODUCT
                if item_id.isdigit():

                    product = products_map.get(int(item_id))

                    if not product:
                        continue

                    # IMPORTANT:
                    # Use the price snapshot captured at checkout.
                    # Do NOT recalculate price from the current Product.

                    customer_price = Decimal(
                        str(item.get("price", 0))
                    )

                    store_price = Decimal(
                        str(item.get("store_price", 0))
                    )

                    loka_extra = Decimal(
                        str(item.get("loka_extra", 0))
                    )

                    original_price = Decimal(
                        str(
                            item.get(
                                "original_price",
                                product.price
                            )
                        )
                    )

                    discount_amount = Decimal(
                        str(
                            item.get(
                                "discount_amount",
                                original_price - store_price
                            )
                        )
                    )

                    OrderItem.objects.create(
                        order=order,
                        product=product,
                        quantity=qty,

                        # Customer-paid price captured at checkout
                        price=customer_price,

                        # Store price captured at checkout
                        store_price=store_price,

                        # LOKA Extra captured at checkout
                        loka_extra=loka_extra,

                        # Original price captured at checkout
                        original_price=original_price,

                        # Store discount only
                        discount_amount=discount_amount
                    )

                # BUNDLE
                elif item_id.startswith("bundle_"):

                    bundle = bundles_map.get(
                        int(item_id.split("_")[1])
                    )

                    if not bundle:
                        continue

                    OrderItem.objects.create(
                        order=order,
                        bundle=bundle,
                        bundle_name=bundle.name,
                        quantity=qty,
                        price=bundle.price,
                        original_price=bundle.price,
                        discount_amount=0
                    )

            # -----------------------------------
            # SAFETY CHECK
            # -----------------------------------
            if not order.items.exists():

                logger.error("No valid items")

                order.delete()

                return HttpResponse(status=400)

            # -----------------------------------
            # CALCULATE LOKA COMMISSION
            # -----------------------------------

            store_sales = Decimal("0.00")

            for order_item in order.items.all():

                # Use saved store price snapshot.
                # For bundles, fall back to original_price.
                if order_item.store_price is not None:
                    item_store_price = order_item.store_price

                elif order_item.original_price is not None:
                    item_store_price = order_item.original_price

                else:
                    item_store_price = order_item.price

                store_sales += (
                    Decimal(str(item_store_price))
                    * Decimal(str(order_item.quantity))
                )

            commission_amount = (
                store_sales
                * order.commission_percent
                / Decimal("100")
            ).quantize(
                Decimal("0.01"),
                rounding=ROUND_HALF_UP
            )


            # -----------------------------------
            # CALCULATE PAYMENT GATEWAY FEE
            # -----------------------------------

            payment_gateway_fee = (
                order.total * Decimal("0.025")
            ).quantize(
                Decimal("0.01"),
                rounding=ROUND_HALF_UP
            )


            # -----------------------------------
            # SAVE ACCOUNTING VALUES
            # -----------------------------------

            order.commission_amount = commission_amount
            order.payment_gateway_fee = payment_gateway_fee

            order.save(update_fields=[
                "commission_amount",
                "payment_gateway_fee"
            ])

            logger.info(
                "Order accounting saved | Order: %s | "
                "Store Sales: %s | Commission: %s | Gateway Fee: %s",
                order.id,
                store_sales,
                commission_amount,
                payment_gateway_fee
            )

            # -----------------------------------
            # SAVE CUSTOMER DELIVERY ADDRESS
            # -----------------------------------
            if pending.customer and order.items.exists():

                save_pending_order_address(pending, pending.customer)

            # -----------------------------------
            # LINK PAYMENT + ORDER TO PENDING
            # -----------------------------------

            pending.payment_id = razorpay_payment_id
            pending.created_order = order
            pending.is_completed = True
            pending.is_payment_processed = True
            pending.is_payment_processing = False

            pending.save(update_fields=[
                "payment_id",
                "created_order",
                "is_completed",
                "is_payment_processed",
                "is_payment_processing",
            ])

            # CUSTOMER FUNNEL: RECORD SUCCESSFUL UPI ORDER
            record_order_placed_activity(order)

            logger.info(
                f"Webhook order created successfully: "
                f"Order #{order.id}, "
                f"PendingOrder #{pending.id}, "
                f"Payment {razorpay_payment_id}"
            )

    except Exception as e:

        logger.error(
            f"WEBHOOK ERROR: {str(e)}",
            exc_info=True
        )

        return HttpResponse(status=500)

    return HttpResponse(status=200)


# =====================================================
# VERIFY OTP
from django.shortcuts import render, get_object_or_404, redirect
from django.utils import timezone
from django.contrib import messages
from django.db import transaction
from decimal import Decimal
from datetime import timedelta
import logging

logger = logging.getLogger(__name__)

'''def verify_otp(request, pending_id):

    try:
        pending = PendingOrder.objects.filter(id=pending_id).first()

        # ❌ If not found → safe redirect (NO 500)
        if not pending:
            messages.error(request, "Session expired. Please try again.")
            return redirect("checkout")

        store = Store.objects.filter(id=pending.store_id).first()

        if not store or not store.is_open():
            return render(request, "verify_otp.html", {
                "pending_order": None,
                "error": "Store is currently closed.",
                "expiry_seconds": 0,
                "show_floating_cart": False,
                'simple_navbar': True,
            })

        # ⏳ Calculate expiry safely
        expiry_seconds = 0
        if pending.otp_expiry:
            expiry_seconds = int((pending.otp_expiry - timezone.now()).total_seconds())
            if expiry_seconds < 0:
                expiry_seconds = 0

        # -------------------------
        # OTP EXPIRED (GET)
        # -------------------------
        if pending.is_expired():
            return render(request, "verify_otp.html", {
                "pending_order": pending,
                "error": "OTP expired. Please resend OTP.",
                "expiry_seconds": 0,
                'simple_navbar': True,
                "show_floating_cart": False
            })

        # =========================
        # POST LOGIC
        # =========================
        if request.method == "POST":

            entered = request.POST.get("otp", "").strip()

            # Expiry check again
            if pending.is_expired():
                return render(request, "verify_otp.html", {
                    "pending_order": pending,
                    "error": "OTP expired. Please resend OTP.",
                    "expiry_seconds": 0,
                    'simple_navbar': True,
                    "show_floating_cart": False
                })

            # Attempts limit
            if pending.otp_attempts >= 3:
                pending.delete()
                return render(request, "verify_otp.html", {
                    "pending_order": None,
                    "error": "Too many wrong attempts. Order cancelled.",
                    "expiry_seconds": 0,
                    'simple_navbar': True,
                    "show_floating_cart": False
                })

            # OTP format validation
            if not entered.isdigit() or len(entered) != 6:
                return render(request, "verify_otp.html", {
                    "pending_order": pending,
                    "error": "Enter valid 6-digit OTP.",
                    "expiry_seconds": expiry_seconds,
                    'simple_navbar': True,
                    "show_floating_cart": False
                })

            # OTP mismatch
            if entered != pending.otp:
                pending.otp_attempts += 1
                pending.save()

                attempts_left = 3 - pending.otp_attempts

                return render(request, "verify_otp.html", {
                    "pending_order": pending,
                    "error": f"Invalid OTP. {attempts_left} attempts left.",
                    "expiry_seconds": expiry_seconds,
                    'simple_navbar': True,
                    "show_floating_cart": False
                })

            # ✅ OTP CORRECT

            cart_items = pending.items_snapshot or {}

            if not cart_items.get("items"):
                return redirect("home")

            # =========================
            # COD FLOW
            # =========================
            if pending.payment_method == "COD":

                with transaction.atomic():

                    order = Order.objects.create(
                        store_id=pending.store_id,
                        commission_percent=pending.commission_percent,
                        customer_name=pending.customer_name,
                        phone=pending.phone,
                        address=pending.address,
                        customer_note=pending.customer_note,
                        latitude=pending.latitude,
                        longitude=pending.longitude,
                        subtotal=pending.subtotal,
                        delivery_fee=pending.delivery_fee,
                        handling_fee=getattr(pending, "handling_fee", 0),
                        discount=pending.discount,
                        store_offer_discount=pending.store_offer_discount,

                        loka_money_used=pending.loka_money_used,
                        final_subtotal=pending.final_subtotal,
                        total_before_loka_money=pending.total_before_loka_money,
                        total_loka_extra=pending.total_loka_extra,

                        coupon_code=pending.coupon_code,
                        total=pending.total,
                        payment_method="COD",
                        status="REQUEST_SUBMITTED"
                    )

                    # Create order items
                    for item_id, item in cart_items["items"].items():

                        if str(item_id).isdigit():

                            try:
                                product = Product.objects.get(
                                    id=int(item_id)
                                )

                                quantity = int(
                                    item.get("quantity", 1)
                                )

                                customer_price = Decimal(
                                    str(item.get("price", 0))
                                )

                                store_price = Decimal(
                                    str(item.get("store_price", 0))
                                )

                                loka_extra = Decimal(
                                    str(item.get("loka_extra", 0))
                                )

                                original_price = Decimal(
                                    str(
                                        item.get(
                                            "original_price",
                                            product.price
                                        )
                                    )
                                )

                                discount_amount = Decimal(
                                    str(
                                        item.get(
                                            "discount_amount",
                                            original_price - store_price
                                        )
                                    )
                                )

                                OrderItem.objects.create(
                                    order=order,
                                    product=product,
                                    quantity=quantity,

                                    price=customer_price,
                                    store_price=store_price,
                                    loka_extra=loka_extra,
                                    original_price=original_price,
                                    discount_amount=discount_amount
                                )

                            except Exception:
                                continue

                        elif str(item_id).startswith("bundle_"):
                            OrderItem.objects.create(
                                order=order,
                                product=None,
                                bundle_name=item.get("name", "Combo"),
                                price=Decimal(str(item.get("price", 0))),
                                quantity=int(item.get("quantity", 1))
                            )
                # SAVE ACTUAL TOTAL LOKA EXTRA
                order.total_loka_extra = calculate_order_loka_extra(order)

                order.save(update_fields=[
                    "total_loka_extra"
                ])

                # Safety: no items
                if not order.items.exists():
                    order.delete()
                    messages.error(request, "Items unavailable. Try again.")
                    return redirect("checkout")

                # Clear cart
                request.session["cart"] = {"store_id": None, "items": {}}

                pending.delete()

                return redirect("order_success", order_id=order.id)

            # =========================
            # UPI FLOW
            # =========================
            elif pending.payment_method == "UPI":

                import razorpay
                from django.conf import settings

                client = razorpay.Client(auth=(
                    settings.RAZORPAY_KEY_ID,
                    settings.RAZORPAY_KEY_SECRET
                ))

                razorpay_order = client.order.create({
                    "amount": int(pending.total * 100),
                    "currency": "INR",
                    "payment_capture": 1
                })

                request.session["razorpay_order_id"] = razorpay_order["id"]
                request.session["pending_id"] = pending.id

                return render(request, "upi_payment.html", {
                    "razorpay_key": settings.RAZORPAY_KEY_ID,
                    "amount": int(pending.total * 100),
                    "razorpay_order_id": razorpay_order["id"],
                    "customer_name": pending.customer_name,
                    "phone": pending.phone,
                    "show_floating_cart": False
                })

        # =========================
        # GET REQUEST
        # =========================
        return render(request, "verify_otp.html", {
            "pending_order": pending,
            "expiry_seconds": expiry_seconds,
            "attempts_left": 3 - pending.otp_attempts,
            'simple_navbar': True,
            "show_floating_cart": False
        })

    except Exception as e:
        logger.error(f"VERIFY OTP ERROR: {e}", exc_info=True)
        return render(request, "verify_otp.html", {
            "pending_order": None,
            "error": "Something went wrong. Please try again.",
            "expiry_seconds": 0,
            'simple_navbar': True,
            "show_floating_cart": False
        })'''

# =====================================================
# RESEND OTP
# =====================================================
'''def resend_otp(request, pending_id):

    pending = get_object_or_404(PendingOrder, id=pending_id)

    # 🔒 LIMIT 1: Max resend count
    if pending.resend_count >= 3:
        return JsonResponse({
            "error": "Maximum resend limit reached"
        }, status=400)

    # 🔒 LIMIT 2: Cooldown (30 sec)
    if not pending.can_resend():
        return JsonResponse({
            "error": "Please wait 30 seconds before resending OTP"
        }, status=400)

    new_otp = str(random.randint(100000, 999999))

    pending.otp = new_otp
    pending.otp_expiry = timezone.now() + timedelta(minutes=5)
    pending.otp_attempts = 0
    pending.resend_count += 1
    pending.save()

    message = f"Your NEW LOKA OTP is {new_otp}. Valid for 5 minutes."

    try:
        send_sms(pending.phone, message)
    except Exception as e:
        logger.error(f"SMS failed: {e}")

    return JsonResponse({
        "success": True,
        "message": "OTP sent successfully"
    })'''

# =====================================================
# ORDERS
# =====================================================
def order_success(request, order_id):

    # ✅ CLEAR CART ALWAYS
    request.session["cart"] = {
        "store_id": None,
        "items": {}
    }

    request.session.modified = True

    order = get_object_or_404(
        Order,
        id=order_id
    )

    return render(
        request,
        "order_success.html",
        {
            "order": order,
            "show_navbar": False,
            "show_floating_cart": False, 'simple_navbar': False,
        }
    )

import traceback
import logging
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render

logger = logging.getLogger(__name__)

def order_tracking(request, order_id):

    try:

        print("\n" + "=" * 80)
        print("ORDER TRACKING REQUEST")
        print("=" * 80)
        print("Order ID:", order_id)
        print("Path:", request.path)
        print("Method:", request.method)

        if request.user.is_authenticated:
            print("User:", request.user.username)
        else:
            print("User: Anonymous")

        print("Customer Phone:", request.session.get("customer_phone"))
        print("=" * 80)

        order = get_object_or_404(
            Order.objects.select_related("store", "assigned_delivery"),
            id=order_id
        )
        order_items = (
            OrderItem.objects
            .filter(order=order)
            .select_related("product", "bundle")
        )

        existing_rating = StoreRating.objects.filter(
            order=order
        ).first()

        context = {
            "order": order,
            "existing_rating": existing_rating,
            "order_items": order_items,
            "show_floating_cart": False,
            "show_navbar": False,
            "simple_navbar": False,
        }

        return render(
            request,
            "order_tracking.html",
            context
        )

    except Exception as e:

        print("\n" + "=" * 80)
        print("🚨 ORDER_TRACKING ERROR")
        print("=" * 80)

        print("\nORDER ID:")
        print(order_id)

        print("\nREQUEST PATH:")
        print(request.path)

        print("\nREQUEST METHOD:")
        print(request.method)

        print("\nUSER:")
        if request.user.is_authenticated:
            print(request.user.username)
        else:
            print("Anonymous")

        print("\nSESSION:")
        try:
            print(dict(request.session))
        except Exception:
            print("Unable to read session")

        print("\nERROR TYPE:")
        print(type(e).__name__)

        print("\nERROR MESSAGE:")
        print(str(e))

        print("\nFULL TRACEBACK:")
        traceback.print_exc()

        print("=" * 80 + "\n")

        logger.exception(
            "ORDER_TRACKING FAILED (order_id=%s)",
            order_id
        )

        return HttpResponse(
            f"""
            <h2>ORDER TRACKING ERROR</h2>

            <p><strong>Order ID:</strong> {order_id}</p>

            <p><strong>Error Type:</strong> {type(e).__name__}</p>

            <p><strong>Error:</strong> {str(e)}</p>

            <hr>

            <pre>{traceback.format_exc()}</pre>
            """,
            status=500
        )

from django.http import JsonResponse

def order_status_api(request, order_id):

    order = get_object_or_404(Order, id=order_id)

    rider_phone = ""

    if order.assigned_delivery:
        profile = getattr(
            order.assigned_delivery,
            "deliverypartnerprofile",
            None
        )

        if profile:
            rider_phone = profile.phone

    return JsonResponse({

        "status": order.status,

        "rider_name":
            order.assigned_delivery.get_full_name()
            if order.assigned_delivery else "",

        "rider_phone": rider_phone,

        "assigned":
            bool(order.assigned_delivery)

    })

def order_tracking_partial(request, order_id):

    order = get_object_or_404(Order, id=order_id)

    existing_rating = StoreRating.objects.filter(
        order=order
    ).first()

    return render(
        request,
        "partials/order_tracking_content.html",
        {
            "order": order,
            "existing_rating": existing_rating,
        }
    )


def my_orders(request):
    """
    Display orders belonging only to the currently
    logged-in LOKA customer.
    """

    customer = get_logged_in_customer(request)

    if not customer:
        return redirect("customer_login")

    phone = customer.phone

    orders = (
        Order.objects
        .filter(phone=phone)
        .select_related("store", "favorite_record")
        .order_by("-created_at")
    )

    favorite_orders = orders.filter(
        favorite_record__isnull=False
    )

    active_orders = orders.filter(
        status__in=[
            "REQUEST_SUBMITTED",
            "ACCEPTED",
            "IN_PROGRESS",
            "PICKED_UP",
            "OUT_FOR_DELIVERY",
        ]
    )

    cancelled_orders = orders.filter(
        status="CANCELLED"
    )
    order_again_store_closed = request.session.pop(
        "order_again_store_closed",
        None
    )

    return render(
        request,
        "my_orders.html",
        {
            "orders": orders,
            "favorite_orders": favorite_orders,
            "active_orders": active_orders,
            "cancelled_orders": cancelled_orders,
            "phone": phone,
            "customer": customer,
            "order_again_store_closed": order_again_store_closed,
            "show_navbar": False,
            "simple_navbar": False,
            "show_floating_cart": False,
        }
    )


from django.views.decorators.http import require_POST
from django.http import JsonResponse

from .models import FavoriteOrder


@require_POST
def toggle_favorite_order(request, order_id):
    """
    Add/remove an order from the logged-in customer's favourites.
    Only delivered orders belonging to the logged-in customer can
    be favourited.
    """

    # -----------------------------------------
    # GET LOGGED-IN CUSTOMER
    # -----------------------------------------
    customer = get_logged_in_customer(request)

    if not customer:
        return JsonResponse(
            {
                "success": False,
                "message": "Please login to continue."
            },
            status=401
        )

    # -----------------------------------------
    # GET CUSTOMER'S OWN ORDER
    # -----------------------------------------
    order = get_object_or_404(
        Order,
        id=order_id,
        phone=customer.phone
    )

    # -----------------------------------------
    # ONLY DELIVERED ORDERS CAN BE FAVOURITES
    # -----------------------------------------
    if order.status != "DELIVERED":
        return JsonResponse(
            {
                "success": False,
                "message": "Only delivered orders can be added to favourites."
            },
            status=400
        )

    # -----------------------------------------
    # TOGGLE FAVOURITE
    # -----------------------------------------
    favorite = FavoriteOrder.objects.filter(
        customer=customer,
        order=order
    ).first()

    if favorite:
        favorite.delete()

        return JsonResponse({
            "success": True,
            "is_favourite": False,
            "message": "Order removed from favourites."
        })

    favorite = FavoriteOrder.objects.create(
        customer=customer,
        order=order
    )

    return JsonResponse({
        "success": True,
        "is_favourite": True,
        "favorite_id": favorite.id,
        "message": "Order added to favourites."
    })
# =====================================================
# SEARCH
# =====================================================

import traceback
import logging

from django.db.models import Q
from django.core.cache import cache
from django.http import HttpResponse

logger = logging.getLogger(__name__)


def search_products(request):

    try:

        query = request.GET.get('q', '').strip()
        highlight_id = request.GET.get("highlight")

        if not query:
            return render(request, 'search_results.html', {
                'query': query,
                'products': [],
                'stores': [],
                "show_floating_cart": True,
                "show_navbar": False,
                "simple_navbar": False

            })

        store_filter = request.GET.get("store")
        min_price = request.GET.get("min_price")
        max_price = request.GET.get("max_price")
        sort = request.GET.get("sort")

        cache_key = (
            f"search_{query or 'empty'}_"
            f"{store_filter}_{sort}_{min_price}_{max_price}"
        )

        ids = cache.get(cache_key)

        # =====================================================
        # CACHE MISS
        # =====================================================
        if not ids:

            products = Product.objects.select_related('store')\
                .prefetch_related('store__timings')\
                .filter(
                    name__icontains=query,
                    is_active=True,
                    store__is_visible=True
                )

            # =========================
            # FILTERS
            # =========================

            if store_filter:
                products = products.filter(store_id=store_filter)

            # Convert queryset to list
            products = list(products)

            # Minimum price filter
            if min_price:
                try:
                    min_value = Decimal(str(min_price))
                    products = [
                        p for p in products
                        if p.customer_price >= min_value
                    ]
                except (ValueError, TypeError):
                    pass

            # Maximum price filter
            if max_price:
                try:
                    max_value = Decimal(str(max_price))
                    products = [
                        p for p in products
                        if p.customer_price <= max_value
                    ]
                except (ValueError, TypeError):
                    pass

            # convert queryset to list for sorting
            products = list(products)

            # =========================
            # SORTING
            # =========================

            if sort == "price_low":
                products.sort(key=lambda x: x.customer_price)

            elif sort == "price_high":
                products.sort(key=lambda x: x.customer_price, reverse=True)

            elif sort == "newest":
                products.sort(key=lambda x: -x.id)

            # =========================
            # SEARCH RANKING
            # =========================

            for p in products:

                p.score = 0

                try:
                    if p.name.lower().startswith(query.lower()):
                        p.score += 3

                    elif query.lower() in p.name.lower():
                        p.score += 2

                    if p.store and query.lower() in p.store.name.lower():
                        p.score += 1

                except Exception as e:
                    logger.warning(f"Ranking error: {e}")
                    p.score = 0

            products.sort(key=lambda x: -x.score)

            ids = [p.id for p in products]

            cache.set(cache_key, ids, 120)

        # =====================================================
        # CACHE HIT
        # =====================================================

        products = list(
            Product.objects.select_related('store')
            .prefetch_related('store__timings')
            .filter(id__in=ids)
        )

        # preserve cached order
        products.sort(key=lambda x: ids.index(x.id))

        # =====================================================
        # STORE STATUS
        # =====================================================

        store_status_map = {}

        for p in products:

            try:

                if not p.store:
                    continue

                store_id = p.store.id

                if store_id not in store_status_map:
                    store_status_map[store_id] = is_store_open_cached(p.store)

            except Exception as e:

                logger.warning(
                    f"Store status error for product {p.id}: {e}"
                )

                store_status_map[store_id] = False

        for p in products:

            try:
                p.open_status = store_status_map.get(
                    p.store.id,
                    False
                )

            except Exception as e:

                logger.warning(f"Open status attach error: {e}")

                p.open_status = False

        stores = Store.objects.all()

        # =========================================
        # PRODUCT AVAILABILITY
        # =========================================

        for product in products:

            product.available_now = product.is_available_now()

        # =========================================
        # AVAILABLE PRODUCTS FIRST
        # UNAVAILABLE PRODUCTS AT BOTTOM
        # =========================================

        products.sort(
            key=lambda p: not (
                p.open_status and p.available_now
            )
        )

        # =========================================
        # AVAILABLE PRODUCTS FIRST
        # UNAVAILABLE PRODUCTS AT BOTTOM
        # =========================================

        products.sort(
            key=lambda p: not (
                p.open_status and p.available_now
            )
        )

        return render(request, 'search_results.html', {
            'query': query,
            'products': products,
            'stores': stores,
            'selected_store': store_filter,
            'selected_sort': sort,
            'min_price': min_price,
            'max_price': max_price,
            "highlight_id": highlight_id,
            "show_navbar": False,
            "simple_navbar": False,
            "show_floating_cart": True

        })

    # =====================================================
    # ERROR LOGGING
    # =====================================================

    except Exception as e:

        print("\n" + "="*70)
        print("🚨 SEARCH VIEW ERROR")
        print("="*70)

        print("QUERY:")
        print(request.GET.get("q"))

        print("\nERROR TYPE:")
        print(type(e).__name__)

        print("\nERROR:")
        print(str(e))

        print("\nTRACEBACK:")
        traceback.print_exc()

        print("="*70 + "\n")

        logger.error(
            "SEARCH VIEW ERROR",
            exc_info=True
        )

        return HttpResponse(
            f"""
            <h2>Search Error</h2>
            <p><strong>{type(e).__name__}</strong></p>
            <pre>{str(e)}</pre>
            """,
            status=500
        )

def search_suggestions(request):

    query = request.GET.get('q', '').strip()

    suggestions = []

    if query:

        # =========================
        # PRODUCTS
        # =========================
        products = Product.objects.select_related('store')\
            .filter(name__icontains=query)[:6]

        for product in products:

            suggestions.append({

                'type': 'product',

                'id': product.id,

                'name': product.name,

                'store_id': product.store.id,

                'store_name': product.store.name,

                'image': (
                    product.image.url
                    if product.image else ''
                ),

                'price': str(
                    product.discount_price or product.price
                )

            })

        # =========================
        # STORES
        # =========================
        stores = Store.objects.filter(
            name__icontains=query
        )[:4]

        for store in stores:

            suggestions.append({

                'type': 'store',

                'id': store.id,

                'name': store.name,

                'store_name': store.name,

            })

    return JsonResponse({
        'results': suggestions
    })

# =====================================================
# AJAX DELIVERY CALCULATION
# =====================================================
def calculate_delivery(request):
    latitude = request.GET.get("latitude")
    longitude = request.GET.get("longitude")
    cart = request.session.get('cart', {'items': {}})

    subtotal = get_cart_details(cart)

    phone = request.GET.get("phone", "").strip()

    delivered_orders = 0

    if re.match(r'^[6-9]\d{9}$', phone):

        delivered_orders = Order.objects.filter(
            phone=phone,
            status="DELIVERED",
            created_at__date__gte=JOURNEY_START_DATE
        ).count()

    next_order_number = delivered_orders + 1

    free_delivery = (
        is_global_free_delivery_active()
        or next_order_number in (5, 10)
    )

    if not latitude or not longitude:
        return JsonResponse({"error": "Missing data"}, status=400)

    if subtotal == 0:
        return JsonResponse({
            "delivery_fee": 0,
            "total": 0,
            "distance": 0
        })

    latitude = float(latitude)
    longitude = float(longitude)
    subtotal = Decimal(subtotal)

    # ---------------------------------
    # GET STORE FROM CURRENT CART
    # ---------------------------------
    store_ids = set()

    for item_id in cart.get("items", {}):

        if item_id.isdigit():
            product = Product.objects.filter(
                id=int(item_id)
            ).only("store_id").first()

            if product:
                store_ids.add(product.store_id)

        elif item_id.startswith("bundle_"):
            try:
                bundle_id = int(item_id.split("_")[1])

                bundle = Bundle.objects.filter(
                    id=bundle_id,
                    is_active=True
                ).only("store_id").first()

                if bundle:
                    store_ids.add(bundle.store_id)

            except (ValueError, IndexError):
                continue

    if len(store_ids) != 1:
        return JsonResponse({
            "error": "Unable to identify the store in your cart."
        }, status=400)

    store = Store.objects.filter(
        id=next(iter(store_ids))
    ).first()

    if not store:
        return JsonResponse({
            "error": "Store not found. Please refresh your cart."
        }, status=400)

    # ---------------------------------
    # STORE TO CUSTOMER DISTANCE
    # ---------------------------------
    distance = get_store_delivery_distance(
        store,
        latitude,
        longitude
    )

    # ---------------------------------
    # DELIVERY RADIUS VALIDATION
    # ---------------------------------
    if distance is None:
        return JsonResponse({
            "error": "Unable to calculate delivery distance."
        }, status=503)

    if distance > 10:
        return JsonResponse({
            "delivery_available": False,
            "distance": round(distance, 2),
            "error": "Delivery is not available at this location."
        })

    if distance is None:
        return JsonResponse({
            "error": "Unable to calculate delivery distance. Please try again."
        }, status=503)

    handling_fee = Decimal(5) if subtotal < 99 else Decimal(9)

    delivery_fee = get_delivery_fee(
        distance,
        subtotal,
        free_delivery
    )

    total = (
        Decimal(subtotal) +
        Decimal(delivery_fee) +
        Decimal(handling_fee)
    )

    # ✅ ROUND PROPERLY
    total = total.quantize(Decimal("1"), rounding=ROUND_HALF_UP)  # integer ₹
    return JsonResponse({
        "delivery_fee": float(delivery_fee),
        "total": float(total),
        "distance": round(distance, 2),
        "free_delivery": free_delivery,
        "delivery_available": True,
    })


import razorpay
import logging
from django.http import HttpResponse
from django.shortcuts import redirect
from django.conf import settings
from django.db import transaction
from decimal import Decimal

logger = logging.getLogger(__name__)

from django.http import JsonResponse
from django.shortcuts import redirect
from django.views.decorators.csrf import csrf_exempt
@csrf_exempt
def payment_success(request):

    pending_id = request.GET.get("pending_id")
    payment_token = request.GET.get("payment_token")

    if not pending_id or not payment_token:
        return render(
            request,
            "payment_processing.html"
        )

    # =====================================================
    # 🔐 VALIDATE PAYMENT SESSION
    # =====================================================

    pending = PendingOrder.objects.filter(
        id=pending_id,
        payment_token=payment_token,
        payment_method="UPI"
    ).first()

    if not pending:
        return render(
            request,
            "payment_processing.html"
        )

    # =====================================================
    # TOKEN EXPIRY
    # =====================================================

    if (
        pending.payment_token_expires_at
        and timezone.now() > pending.payment_token_expires_at
    ):
        return render(
            request,
            "payment_processing.html"
        )

    # =====================================================
    # 🔐 RESTORE CUSTOMER SESSION
    # =====================================================

    # Preserve the customer already present in this session.
    logged_in_customer = get_logged_in_customer(request)
    request.session["customer_phone"] = pending.phone

    customer = Customer.objects.filter(
        phone=pending.phone
    ).first()

    if customer:
        request.session["customer_id"] = customer.id

    request.session["pending_id"] = pending.id

    request.session.modified = True

    # =====================================================
    # WEBHOOK COMPLETED?
    # =====================================================

    if pending.is_completed:

        order = pending.created_order

        if order:

            request.session["cart"] = {
                "store_id": None,
                "items": {}
            }

            request.session.pop(
                "pending_id",
                None
            )

            request.session.modified = True

            return redirect(
                "order_success",
                order_id=order.id
            )

    return render(
        request,
        "payment_processing.html"
    )

from django.http import JsonResponse

def check_payment_status(request):

    order_id = request.GET.get("order_id")
    payment_token = request.GET.get("payment_token")

    if not order_id or not payment_token:
        return JsonResponse({
            "success": False,
            "message": "Invalid payment session"
        }, status=403)

    pending = PendingOrder.objects.filter(
        razorpay_order_id=order_id,
        payment_token=payment_token,
        payment_method="UPI"
    ).first()

    if not pending:
        return JsonResponse({
            "success": False,
            "message": "Invalid payment session"
        }, status=403)

    # Token expiry
    if (
        pending.payment_token_expires_at
        and timezone.now() > pending.payment_token_expires_at
    ):
        return JsonResponse({
            "success": False,
            "message": "Payment session expired"
        }, status=403)

    # -----------------------------------
    # ORDER ALREADY LINKED
    # -----------------------------------

    if pending.created_order_id:

        order = pending.created_order

        request.session["cart"] = {
            "store_id": None,
            "items": {}
        }

        request.session.pop("pending_id", None)

        request.session.modified = True

        return JsonResponse({
            "success": True,
            "redirect_url": f"/order-success/{order.id}/"
        })

    # -----------------------------------
    # PAYMENT COMPLETED BUT ORDER LINK
    # MAY NOT HAVE BEEN SAVED YET
    # -----------------------------------

    if pending.is_completed:

        order = Order.objects.filter(
            payment_id=pending.payment_id
        ).first()

        if order:

            # Repair the relationship
            pending.created_order = order
            pending.save(
                update_fields=["created_order"]
            )

            request.session["cart"] = {
                "store_id": None,
                "items": {}
            }

            request.session.pop("pending_id", None)

            request.session.modified = True

            return JsonResponse({
                "success": True,
                "redirect_url": f"/order-success/{order.id}/"
            })

    # -----------------------------------
    # STILL PROCESSING
    # -----------------------------------

    return JsonResponse({
        "success": False
    })


def mark_out_for_delivery(request, order_id):

    if not request.user.is_staff:
        return JsonResponse({"error": "Unauthorized"}, status=403)

    order = get_object_or_404(Order, id=order_id)

    order.status = "OUT_FOR_DELIVERY"
    order.save()

    try:
        message = f"""Your order #{order.id} is out for delivery 🚴 Delivery Partner Phone: {order.delivery_partner_phone}"""

        send_sms(order.phone, message)

    except Exception as e:
        logger.error(f"Out for delivery SMS failed: {e}")

    return JsonResponse({
        "success": True
    })



import razorpay
from django.conf import settings

from django.http import HttpResponseForbidden

def cancel_order(request, order_id):

    order = get_object_or_404(Order, id=order_id)

    # --------------------------------
    # SECURITY CHECK
    # --------------------------------
    customer_phone = request.session.get("customer_phone")

    if not customer_phone:
        return HttpResponseForbidden("Unauthorized")

    if customer_phone != order.phone:
        return HttpResponseForbidden("Unauthorized")

    # --------------------------------
    # ALLOW ONLY EARLY CANCELLATION
    # --------------------------------
    if order.status not in ["REQUEST_SUBMITTED", "ACCEPTED"]:
        return redirect("order_tracking", order_id=order.id)

    # --------------------------------
    # COD FLOW
    # --------------------------------
    if order.payment_method == "COD":

        with transaction.atomic():

            order.status = "CANCELLED"
            order.save(update_fields=["status"])

            # -----------------------------------
            # REFUND LOKA MONEY — COD
            # -----------------------------------
            if order.loka_money_used > Decimal("0.00"):
                refund_loka_money(
                    order=order,
                    description="LOKA Money refunded for cancelled order"
                )

        return redirect("order_tracking", order_id=order.id)

    # --------------------------------
    # UPI REFUND FLOW
    # --------------------------------
    if order.payment_method == "UPI":

        if order.is_refunded:
            return redirect("order_tracking", order_id=order.id)

        client = razorpay.Client(
            auth=(
                settings.RAZORPAY_KEY_ID,
                settings.RAZORPAY_KEY_SECRET
            )
        )

        refund_amount = to_paise(order.total)

        try:

            # -----------------------------------
            # RAZORPAY REFUND
            # -----------------------------------
            refund = client.payment.refund(
                order.payment_id,
                {"amount": refund_amount}
            )

            # -----------------------------------
            # REFUND LOKA MONEY
            # -----------------------------------
            if order.loka_money_used > Decimal("0.00"):
                refund_loka_money(
                    order=order,
                    description="LOKA Money refunded for cancelled UPI order"
                )

            # -----------------------------------
            # MARK ORDER REFUNDED
            # -----------------------------------
            order.status = "CANCELLED"
            order.refund_id = refund["id"]
            order.refund_amount = order.total
            order.is_refunded = True

            order.save(update_fields=[
                "status",
                "refund_id",
                "refund_amount",
                "is_refunded"
            ])

        except Exception as e:

            logger.error(
                f"UPI refund failed for order {order.id}: {str(e)}"
            )

            return HttpResponse(
                "Refund failed. Contact support."
            )

        return redirect(
            "order_tracking",
            order_id=order.id
        )

    return redirect("order_tracking", order_id=order.id)

from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from django.http import HttpResponse
import io


def generate_invoice(request, order_id):
    """
    Concept C — Watermark + PAID stamp invoice.
    Brand: forest green (#2D5A27) + orange (#E8621A).
    Uses canvas-level drawing for full layout control.
    """
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.colors import HexColor
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    import io, os
    from django.conf import settings

    order = get_object_or_404(Order, id=order_id)

    # ── Fonts ──
    font_path = os.path.join(settings.BASE_DIR, "static/fonts/NotoSans-Regular.ttf")
    font_bold_path = os.path.join(settings.BASE_DIR, "static/fonts/NotoSans-Bold.ttf")

    try:
        pdfmetrics.registerFont(TTFont("Noto", font_path))
        pdfmetrics.registerFont(TTFont("Noto-Bold", font_bold_path))
        FONT_REG  = "Noto"
        FONT_BOLD = "Noto-Bold"
    except Exception:
        FONT_REG  = "Helvetica"
        FONT_BOLD = "Helvetica-Bold"

    # ── Brand colours ──
    GREEN_DARK  = HexColor('#1A3A16')
    GREEN_MID   = HexColor('#2D5A27')
    GREEN_LIGHT = HexColor('#EAF2E8')
    ORANGE      = HexColor('#E8621A')
    GREY_TEXT   = HexColor('#9AA899')
    GREY_BORDER = HexColor('#E0E8DF')
    GREY_LIGHT  = HexColor('#D0E4CE')
    OFF_WHITE   = HexColor('#F7F9F6')
    TEXT_DARK   = HexColor('#1A2E19')
    TEXT_MID    = HexColor('#6B7B69')

    W, H   = A4
    margin = 18 * mm
    cw     = W - 2 * margin   # content width

    buffer = io.BytesIO()
    c = rl_canvas.Canvas(buffer, pagesize=A4)
    c.setTitle(f"LOKA Invoice #{order.id}")

    # ─────────────────────────────────────────
    # WATERMARK
    # ─────────────────────────────────────────
    c.saveState()
    c.setFillColor(GREEN_MID)
    c.setFillAlpha(0.032)
    c.setFont(FONT_BOLD, 88)
    c.translate(W / 2, H / 2)
    c.rotate(28)
    c.drawCentredString(0, 0, "LOKA")
    c.restoreState()

    y = H - 18 * mm

    # ─────────────────────────────────────────
    # LOGO MARK  (green rounded square + orange bar)
    # ─────────────────────────────────────────
    ls = 11 * mm   # logo square size
    c.setFillColor(GREEN_MID)
    c.roundRect(margin, y - ls, ls, ls, 2 * mm, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont(FONT_BOLD, 8)
    c.drawString(margin + ls * 0.17, y - ls * 0.72, "L")
    c.setFillColor(ORANGE)
    c.rect(margin + ls * 0.4, y - ls * 0.52, ls * 0.42, ls * 0.15, fill=1, stroke=0)

    # Brand name
    c.setFillColor(GREEN_MID)
    c.setFont(FONT_BOLD, 18)
    c.drawString(margin + ls + 3 * mm, y - 5.5 * mm, "LOKA")
    c.setFillColor(GREY_TEXT)
    c.setFont(FONT_REG, 7)
    c.drawString(margin + ls + 3 * mm, y - 10.5 * mm, "Loka Marketplace  ·  loka-store.online")

    # Invoice number (top right)
    c.setFillColor(GREY_TEXT)
    c.setFont(FONT_REG, 7)
    c.drawRightString(W - margin, y - 1 * mm, "INVOICE")
    c.setFillColor(TEXT_DARK)
    c.setFont(FONT_BOLD, 16)
    c.drawRightString(W - margin, y - 7 * mm, f"#{order.id}")
    c.setFillColor(GREY_TEXT)
    c.setFont(FONT_REG, 8)
    c.drawRightString(W - margin, y - 12.5 * mm, order.created_at.strftime("%d %b %Y"))

    y -= 18 * mm

    # ─────────────────────────────────────────
    # GRADIENT DIVIDER  (orange → green)
    # ─────────────────────────────────────────
    steps = 80
    seg   = cw / steps
    for i in range(steps):
        t = i / steps
        r = int(0xE8 + (0x2D - 0xE8) * t)
        g = int(0x62 + (0x5A - 0x62) * t)
        b = int(0x1A + (0x27 - 0x1A) * t)
        c.setFillColorRGB(r / 255, g / 255, b / 255)
        c.rect(margin + i * seg, y, seg + 0.6, 2 * mm, fill=1, stroke=0)

    y -= 7 * mm

    # ─────────────────────────────────────────
    # TWO-COLUMN  Bill to / Invoice details
    # ─────────────────────────────────────────
    col_w = cw / 2 - 5 * mm

    def label(x, yy, txt):
        c.setFillColor(GREY_TEXT)
        c.setFont(FONT_REG, 7)
        c.drawString(x, yy, txt.upper())

    def val(x, yy, txt, bold=False):
        c.setFillColor(TEXT_DARK)
        c.setFont(FONT_BOLD if bold else FONT_REG, 9)
        c.drawString(x, yy, txt)

    label(margin, y, "Bill To")
    y -= 5 * mm
    val(margin, y, order.customer_name, bold=True)
    y -= 4.5 * mm
    val(margin, y, str(order.phone))
    y -= 4.5 * mm
    # truncate address so it stays on one line
    addr = str(order.address)[:55]
    val(margin, y, addr)

    # right column
    rx = margin + col_w + 8 * mm
    ry = y + 9 * mm
    label(rx, ry, "Invoice Details")
    ry -= 5 * mm
    val(rx, ry, f"Date: {order.created_at.strftime('%d %b %Y')}")
    ry -= 4.5 * mm
    val(rx, ry, f"Payment: {order.payment_method}")
    ry -= 4.5 * mm
    val(rx, ry, f"Store: {order.store.name}")

    y -= 12 * mm

    # ─────────────────────────────────────────
    # ITEMS TABLE
    # ─────────────────────────────────────────
    col_widths = [cw - 72 * mm, 18 * mm, 27 * mm, 27 * mm]
    headers    = ["Product", "Qty", "Price", "Total"]

    # Table header bar
    hh = 8.5 * mm
    c.setFillColor(GREEN_MID)
    c.roundRect(margin, y - hh, cw, hh, 2 * mm, fill=1, stroke=0)

    hx = margin + 3 * mm
    c.setFillColor(colors.white)
    c.setFont(FONT_BOLD, 7.5)
    for i, h in enumerate(headers):
        if i == 0:
            c.drawString(hx, y - 5.8 * mm, h)
        else:
            c.drawRightString(hx + col_widths[i] - 2 * mm, y - 5.8 * mm, h)
        hx += col_widths[i]

    y -= hh

    # Item rows
    for idx, item in enumerate(order.items.all()):
        rh   = 8.5 * mm
        bg   = OFF_WHITE if idx % 2 == 0 else colors.white
        c.setFillColor(bg)
        c.rect(margin, y - rh, cw, rh, fill=1, stroke=0)

        name = item.product.name if item.product else (item.bundle_name or "Combo")
        name = name[:55]
        price    = float(item.price)
        subtotal = float(item.price * item.quantity)

        ix = margin + 3 * mm
        c.setFillColor(TEXT_DARK)
        c.setFont(FONT_REG, 8.5)
        c.drawString(ix, y - 5.8 * mm, name)
        ix += col_widths[0]
        c.drawRightString(ix + col_widths[1] - 2 * mm, y - 5.8 * mm, str(item.quantity))
        ix += col_widths[1]
        c.drawRightString(ix + col_widths[2] - 2 * mm, y - 5.8 * mm, f"Rs.{price:.0f}")
        ix += col_widths[2]
        c.drawRightString(ix + col_widths[3] - 2 * mm, y - 5.8 * mm, f"Rs.{subtotal:.0f}")

        y -= rh
        c.setStrokeColor(GREY_BORDER)
        c.setLineWidth(0.3)
        c.line(margin, y, margin + cw, y)

    y -= 5 * mm

    # ─────────────────────────────────────────
    # TOTALS BOX
    # ─────────────────────────────────────────
    totals_data = [("Subtotal", float(order.subtotal))]
    if order.delivery_fee > 0:
        totals_data.append(("Delivery", float(order.delivery_fee)))
    if order.handling_fee > 0:
        totals_data.append(("Handling Fee", float(order.handling_fee)))
    if order.discount > 0:
        totals_data.append(("Coupon Discount", -float(order.discount)))
    totals_data.append(("Total", float(order.total)))

    box_h = len(totals_data) * 6.5 * mm + 12 * mm
    c.setFillColor(OFF_WHITE)
    c.roundRect(margin, y - box_h, cw, box_h, 2 * mm, fill=1, stroke=0)

    ty = y - 6.5 * mm
    right_edge = margin + cw - 3 * mm
    label_x    = margin + cw * 0.52

    for label_txt, amount in totals_data[:-1]:
        c.setFillColor(TEXT_MID)
        c.setFont(FONT_REG, 8.5)
        c.drawString(label_x, ty, label_txt)
        prefix = "-Rs." if amount < 0 else "Rs."
        c.drawRightString(right_edge, ty, f"{prefix}{abs(amount):.0f}")
        ty -= 6.5 * mm

    # dashed separator
    c.setStrokeColor(GREY_LIGHT)
    c.setLineWidth(0.5)
    c.setDash(2, 3)
    c.line(label_x, ty + 4 * mm, right_edge, ty + 4 * mm)
    c.setDash()

    # grand total
    c.setFillColor(GREEN_DARK)
    c.setFont(FONT_BOLD, 13)
    c.drawString(label_x, ty, "Total")
    c.drawRightString(right_edge, ty, f"Rs.{float(order.total):.0f}")

    y -= box_h + 6 * mm

    # ─────────────────────────────────────────
    # DELIVERED STAMP  (rotated, right side)
    # ─────────────────────────────────────────
    c.saveState()
    stamp_cx = margin + cw * 0.78
    stamp_cy = y + 14 * mm
    c.translate(stamp_cx, stamp_cy)
    c.rotate(-8)
    c.setStrokeColor(GREEN_MID)
    c.setFillColor(GREEN_LIGHT)
    c.setLineWidth(1.5)
    c.roundRect(-14 * mm, -4 * mm, 28 * mm, 10 * mm, 2 * mm, fill=1, stroke=1)
    c.setFillColor(GREEN_MID)
    c.setFont(FONT_BOLD, 8)
    c.drawCentredString(0, -1 * mm, f"{order.status}  \u2713")
    c.restoreState()

    # refund note if applicable
    if order.is_refunded:
        c.setFillColor(ORANGE)
        c.setFont(FONT_REG, 8)
        c.drawString(margin, y - 2 * mm, f"Refunded: Rs.{float(order.refund_amount):.0f}")

    y -= 10 * mm

    # ─────────────────────────────────────────
    # FOOTER
    # ─────────────────────────────────────────
    footer_h = 18 * mm
    c.setFillColor(GREEN_DARK)
    c.rect(0, 0, W, footer_h, fill=1, stroke=0)

    c.setFillColor(colors.white)
    c.setFont(FONT_BOLD, 8.5)
    c.drawString(margin, 13 * mm, "Thank you for ordering with LOKA!")
    c.setFont(FONT_REG, 7)
    c.setFillColor(HexColor('#A8C9A5'))
    c.drawString(margin, 8.5 * mm, "loka-store.online  ·  आपल्यासाठी, आपल्या लोकांसाठी")

    c.setFillColor(HexColor('#A8C9A5'))
    c.setFont(FONT_REG, 7)
    c.drawRightString(W - margin, 13 * mm, f"Order #{order.id}")
    c.drawRightString(W - margin, 8.5 * mm, order.payment_method)

    # orange accent strip at very bottom
    c.setFillColor(ORANGE)
    c.rect(0, 0, W, 3 * mm, fill=1, stroke=0)

    # ─────────────────────────────────────────
    # BUILD & RETURN
    # ─────────────────────────────────────────
    c.save()
    buffer.seek(0)

    response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="loka-invoice-{order.id}.pdf"'
    return response

from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.lib import colors
from reportlab.platypus import TableStyle
from django.http import HttpResponse
import io
from .models import Order


def generate_delivery_pdf(request, order_id):

    order = get_object_or_404(Order, id=order_id)

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer)
    elements = []
    styles = getSampleStyleSheet()
    styles['Title'].fontName = 'Noto'
    styles['Heading2'].fontName = 'Noto'
    styles['Normal'].fontName = 'Noto'

    elements.append(Paragraph("<b>Delivery Slip</b>", styles['Title']))
    elements.append(Spacer(1, 0.3 * inch))

    elements.append(Paragraph(f"<b>Order ID:</b> #{order.id}", styles['Normal']))
    elements.append(Spacer(1, 0.2 * inch))

    elements.append(Paragraph(f"<b>Customer:</b> {order.customer_name}", styles['Normal']))

    # Phone with Call link
    call_link = f"tel:{order.phone}"

    elements.append(Paragraph(
        f"<b>Phone:</b> {order.phone}  |  <a href='{call_link}' color='blue'>Call Now</a>",
        styles['Normal']
    ))

    elements.append(Paragraph(f"<b>Store:</b> {order.store.name}", styles['Normal']))

    elements.append(Spacer(1, 0.2 * inch))

    # Address
    elements.append(Paragraph(f"<b>Address:</b> {order.address}", styles['Normal']))

    # Google Maps Link (using latitude & longitude)
    if order.latitude and order.longitude:
        map_link = f"https://www.google.com/maps?q={order.latitude},{order.longitude}"
        elements.append(Paragraph(
            f"<b>Google Maps:</b> <a href='{map_link}' color='blue'>Open Location</a>",
            styles['Normal']
        ))

    elements.append(Spacer(1, 0.2 * inch))

    # 📝 CUSTOMER NOTE
    if order.customer_note:

        safe_note = escape(order.customer_note)

        elements.append(
            Paragraph(
                f"<b>Customer Note:</b><br/>{safe_note}",
                styles['Normal']
            )
        )

        elements.append(
            Spacer(1, 0.3 * inch)
        )

    data = [["Product", "Qty", "Price", "Subtotal"]]

    for item in order.items.all():
        subtotal = item.price * item.quantity
        data.append([
            item.product.name if item.product else item.bundle_name,
            str(item.quantity),
            f"₹{item.price}",
            f"₹{subtotal}"
        ])

    # Summary rows

    data.append(["", "", "Subtotal:", f"₹{order.subtotal}"])

    if order.delivery_fee > 0:
        data.append(["", "", "Delivery Fee:", f"₹{order.delivery_fee}"])

    if order.handling_fee > 0:
        data.append(["", "", "handling Fee:", f"₹{order.handling_fee}"])

    if order.discount > 0:
        data.append(["", "", "Discount:", f"-₹{order.discount}"])

    data.append(["", "", "Grand Total:", f"₹{order.total}"])

    table = Table(data, colWidths=[2.5 * inch, 0.7 * inch, 1 * inch, 1 * inch])
    table.setStyle(TableStyle([

        ('FONTNAME', (0,0), (-1,-1), 'Noto'),

        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),

        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),

        ('ALIGN', (1, 1), (-1, -1), 'CENTER')

    ]))

    elements.append(table)

    doc.build(elements)
    buffer.seek(0)

    return HttpResponse(buffer, content_type='application/pdf')

from xml.sax.saxutils import escape
def generate_store_pdf(request, order_id):

    order = Order.objects.get(id=order_id)

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer)
    elements = []
    styles = getSampleStyleSheet()
    styles['Title'].fontName = 'Noto'
    styles['Heading2'].fontName = 'Noto'
    styles['Normal'].fontName = 'Noto'

    elements.append(Paragraph("<b>Store Order Slip</b>", styles['Title']))
    elements.append(Spacer(1, 0.3 * inch))
    elements.append(
        Paragraph(
            f"<b>Store:</b> {order.store.name}",
            styles['Normal']
        )
    )

    # 📝 CUSTOMER NOTE
    if order.customer_note:

        safe_note = escape(order.customer_note)

        elements.append(
            Paragraph(
                f"<b>Customer Note:</b><br/>{safe_note}",
                styles['Normal']
            )
        )

        elements.append(
            Spacer(1, 0.2 * inch)
        )

    elements.append(Spacer(1, 0.3 * inch))

    data = [["Product", "Qty", "Price"]]

    store_subtotal = Decimal("0.00")

    for item in order.items.all():

        store_price = (
            item.store_price
            if item.store_price is not None
            else item.price
        )

        item_total = Decimal(str(store_price)) * item.quantity
        store_subtotal += item_total

        data.append([
            item.product.name if item.product else item.bundle_name,
            str(item.quantity),
            f"₹{store_price}"
        ])

    data.append(["", "Total:", f"₹{store_subtotal}"])

    table = Table(data, colWidths=[3 * inch, 1 * inch, 1 * inch])
    table.setStyle(TableStyle([

        ('FONTNAME', (0,0), (-1,-1), 'Noto'),

        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),

        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),

        ('ALIGN', (1, 1), (-1, -1), 'CENTER')

    ]))
    elements.append(table)

    doc.build(elements)
    buffer.seek(0)

    return HttpResponse(buffer, content_type='application/pdf')

from django.http import JsonResponse
from .models import Order

from django.db.models import Q

from django.http import JsonResponse

def check_free_delivery(request):

    phone = request.GET.get("phone", "").strip()

    if not re.match(r'^[6-9]\d{9}$', phone):
        return JsonResponse({
            "next_is_free": False,
            "hide_message": True
        })

    delivered_orders = Order.objects.filter(
        phone=phone,
        status="DELIVERED",
        created_at__date__gte=JOURNEY_START_DATE
    ).count()

    next_order = delivered_orders + 1

    # 5th or 10th order
    if next_order in [5, 10]:
        return JsonResponse({
            "next_is_free": True,
            "order_count": delivered_orders
        })

    # Stop showing messages after 10 delivered orders
    if delivered_orders >= 10:
        return JsonResponse({
            "next_is_free": False,
            "hide_message": True
        })

    return JsonResponse({
        "next_is_free": False,
        "order_count": delivered_orders
    })

def combo_detail(request, combo_id):

    combo = get_object_or_404(
        Bundle.objects.prefetch_related(
            "items__product"
        ),
        id=combo_id,
        is_active=True,
        store__is_visible=True
    )

    items = []

    for item in combo.items.all():

        product = item.product

        items.append({
            "name": (
                product.name
                if product else item.bundle_name
            ),
            "qty": item.quantity
        })

    return JsonResponse({
        "name": combo.name,
        "price": float(combo.price),
        "items": items
    })

import random

'''def send_delivery_otp(request, order_id):

    if not request.user.is_staff:
        return JsonResponse({"error": "Unauthorized"}, status=403)

    order = Order.objects.get(id=order_id)

    otp = str(random.randint(100000,999999))

    order.delivery_otp = otp
    order.delivery_otp_sent_at = timezone.now()
    order.save()

    customer_msg = f"Your delivery OTP is {otp}. Share with delivery partner."

    partner_msg = f"Order #{order.id} delivery OTP is {otp}. Collect from customer."

    try:
        # Send to customer
        send_sms(order.phone, customer_msg)

        # Send to delivery partner
        if order.delivery_partner_phone:
            send_sms(order.delivery_partner_phone, partner_msg)

    except Exception as e:
        logger.error(f"Delivery OTP SMS failed: {e}")

    return JsonResponse({
        "success": True,
        "message": "Delivery OTP sent to customer & partner"
    })'''


from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.core.exceptions import PermissionDenied


@login_required
@require_POST
def toggle_free_delivery_campaign(request):

    if not request.user.is_staff:
        raise PermissionDenied

    campaign, created = (
        FreeDeliveryCampaign.objects.get_or_create(
            pk=1,
            defaults={"is_active": False}
        )
    )

    campaign.is_active = not campaign.is_active
    campaign.save(update_fields=["is_active", "updated_at"])

    if campaign.is_active:

        messages.success(
            request,
            "Free Delivery Campaign successfully STARTED!"
        )

    else:

        messages.success(
            request,
            "Free Delivery Campaign successfully STOPPED!"
        )

    return redirect("admin_dashboard")


from django.db.models import Sum, Count
from django.db.models.functions import TruncDate, ExtractHour
import json


import traceback
import logging

logger = logging.getLogger(__name__)

def admin_dashboard(request):

    try:

        # ====================================
        # YOUR EXISTING CODE
        # ====================================

        total_revenue = (
            Order.objects.filter(status="DELIVERED")
            .aggregate(total=Sum("total"))["total"] or 0
        )

        total_orders = Order.objects.count()

        todays_orders = Order.objects.filter(
            created_at__date=timezone.now().date()
        ).count()

        avg_order_value = (
            total_revenue / total_orders
            if total_orders > 0 else 0
        )

        repeat_customers = (
            Order.objects.values("phone")
            .annotate(c=Count("id"))
            .filter(c__gt=1)
            .count()
        )

        delivered = Order.objects.filter(
            status="DELIVERED"
        ).count()

        delivery_success = (
            round((delivered / total_orders) * 100, 2)
            if total_orders else 0
        )

        cod_orders = Order.objects.filter(
            payment_method="COD"
        ).count()

        upi_orders = Order.objects.filter(
            payment_method="UPI"
        ).count()

        # ====================================
        # PLATFORM COMMISSION
        # ====================================

        platform_commission = Decimal(0)

        delivered_orders = Order.objects.filter(
            status="DELIVERED"
        ).select_related("store")

        for order in delivered_orders:

            store_percent = (
                order.commission_percent or 0
            )

            store_subtotal = Decimal("0.00")

            for item in order.items.all():

                store_price = (
                    item.store_price
                    if item.store_price is not None
                    else item.price
                )

                store_subtotal += (
                    Decimal(store_price) * item.quantity
                )

            commission = (
                store_subtotal
                * Decimal(store_percent)
            ) / Decimal("100")

            platform_commission += commission

        # ====================================
        # TOP PRODUCTS
        # ====================================

        top_products = (
            OrderItem.objects
            .values("product__name")
            .annotate(total_qty=Sum("quantity"))
            .order_by("-total_qty")[:10]
        )

        # ====================================
        # TOP STORES
        # ====================================

        top_stores = (
            Order.objects
            .values("store__name")
            .annotate(revenue=Sum("total"))
            .order_by("-revenue")[:10]
        )

        # ====================================
        # CHART DATA
        # ====================================

        last_7_days = []

        labels = []
        revenues = []

        for i in range(6, -1, -1):

            day = timezone.now().date() - timedelta(days=i)

            revenue = (
                Order.objects.filter(
                    created_at__date=day,
                    status="DELIVERED"
                ).aggregate(
                    total=Sum("total")
                )["total"] or 0
            )

            labels.append(day.strftime("%d %b"))
            revenues.append(float(revenue))

        # ====================================
        # HOURLY ORDERS
        # ====================================

        hourly_orders = []

        for hour in range(10, 22):

            count = Order.objects.filter(
                created_at__hour=hour
            ).count()

            hourly_orders.append(count)


        free_delivery_campaign_active = (
            is_global_free_delivery_active()
        )

        # ====================================
        # TEMPLATE RENDER
        # ====================================

        return render(request, "admin_dashboard.html", {

            "total_revenue": total_revenue,
            "platform_commission": round(platform_commission, 2),
            "total_orders": total_orders,
            "todays_orders": todays_orders,
            "avg_order_value": avg_order_value,
            "repeat_customers": repeat_customers,
            "delivery_success": delivery_success,

            "cod_orders": cod_orders,
            "upi_orders": upi_orders,

            "top_products": top_products,
            "top_stores": top_stores,

            "labels": json.dumps(labels),
            "revenues": json.dumps(revenues),
            "hourly_orders": json.dumps(hourly_orders),
            "simple_navbar": True,
            "free_delivery_campaign_active": free_delivery_campaign_active,
            "show_navbar": False,
            "show_floating_cart": False

        })

    except Exception as e:

        print("\n" + "="*80)
        print("🚨 ADMIN DASHBOARD ERROR")
        print("="*80)

        print("\nERROR TYPE:")
        print(type(e).__name__)

        print("\nERROR MESSAGE:")
        print(str(e))

        print("\nFULL TRACEBACK:")
        traceback.print_exc()

        print("\nDATABASE QUERIES:")
        try:
            for q in connection.queries[-10:]:
                print(q)
        except:
            print("Could not fetch queries")

        print("="*80 + "\n")

        logger.error(
            "ADMIN DASHBOARD ERROR",
            exc_info=True
        )

        return HttpResponse(

            f"""
            <h1>Dashboard Error</h1>

            <h3>{type(e).__name__}</h3>

            <pre>{str(e)}</pre>
            """,

            status=500
        )

from .models import Coupon
from .models import CouponUsage

@transaction.atomic
def apply_coupon(request):

    code = request.GET.get("code", "").strip().upper()
    phone = request.GET.get("phone", "").strip()

    if not code:
        return JsonResponse({
            "success": False,
            "message": "Enter coupon code"
        })

    try:

        # -----------------------------------
        # LOCK COUPON ROW
        # -----------------------------------
        coupon = Coupon.objects.select_for_update().get(
            code=code,
            is_active=True
        )

        # -----------------------------------
        # CUSTOMER OWNERSHIP CHECK
        # -----------------------------------

        if coupon.customer:

            if not phone:
                return JsonResponse({
                    "success": False,
                    "message": "Please login to use this coupon."
                })

            if coupon.customer.phone != phone:
                return JsonResponse({
                    "success": False,
                    "message": "This coupon is not available for your account."
                })

    except Coupon.DoesNotExist:

        return JsonResponse({
            "success": False,
            "message": "Invalid coupon"
        })

    # -----------------------------------
    # CART
    # -----------------------------------
    try:

        cart = request.session.get("cart") or {
            "items": {}
        }

        subtotal = get_cart_details(cart)

    except:

        subtotal = Decimal(0)

    now = timezone.now()

    # -----------------------------------
    # DATE VALIDATION
    # -----------------------------------
    if now < coupon.valid_from or now > coupon.valid_to:

        return JsonResponse({
            "success": False,
            "message": "Coupon expired"
        })

    # -----------------------------------
    # MIN ORDER
    # -----------------------------------
    if subtotal < coupon.min_order_value:

        return JsonResponse({
            "success": False,
            "message": f"Minimum order ₹{coupon.min_order_value} required"
        })

    # -----------------------------------
    # USAGE LIMIT
    # -----------------------------------
    if coupon.used_count >= coupon.usage_limit:

        return JsonResponse({
            "success": False,
            "message": "Coupon fully used"
        })

    # -----------------------------------
    # PHONE REUSE CHECK
    # -----------------------------------
    if phone:

        already_used = CouponUsage.objects.filter(
            coupon=coupon,
            phone=phone
        ).exists()

        if already_used:

            return JsonResponse({
                "success": False,
                "message": "Coupon already used"
            })

    # -----------------------------------
    # CALCULATE DISCOUNT
    # -----------------------------------
    if coupon.discount_type == "PERCENT":

        discount = (
            subtotal * coupon.discount_value / 100
        )

        if coupon.max_discount:

            discount = min(
                discount,
                coupon.max_discount
            )

    else:

        discount = coupon.discount_value

    # -----------------------------------
    # SAVE TEMP SESSION
    # -----------------------------------
    request.session["applied_coupon"] = {
        "code": coupon.code,
        "discount": str(discount)
    }

    request.session.modified = True

    return JsonResponse({

        "success": True,
        "discount": float(discount),
        "message": "Coupon applied"

    })

from django.http import JsonResponse
from django.utils import timezone
from django.db.models import Q

from .models import Coupon, CouponUsage, Customer


def available_coupons(request):

    phone = request.GET.get("phone", "").strip()
    search = request.GET.get("q", "").strip().upper()

    if not phone:
        return JsonResponse({
            "success": True,
            "coupons": []
        })

    now = timezone.now()

    # -------------------------------------------------
    # FIND CUSTOMER
    # -------------------------------------------------

    customer = Customer.objects.filter(
        phone=phone
    ).first()

    # -------------------------------------------------
    # PUBLIC + CUSTOMER-SPECIFIC COUPONS
    # -------------------------------------------------

    coupon_filter = Q(customer__isnull=True)

    if customer:
        coupon_filter |= Q(customer=customer)

    coupons = Coupon.objects.filter(
        coupon_filter,
        is_active=True,
        valid_from__lte=now,
        valid_to__gte=now,
    )

    # -------------------------------------------------
    # SEARCH / AUTOCOMPLETE
    # -------------------------------------------------

    if search:
        coupons = coupons.filter(
            code__istartswith=search
        )

    # -------------------------------------------------
    # REMOVE FULLY USED COUPONS
    # -------------------------------------------------

    coupons = coupons.filter(
        used_count__lt=F("usage_limit")
    )

    # -------------------------------------------------
    # REMOVE COUPONS ALREADY USED BY THIS CUSTOMER
    # -------------------------------------------------

    used_coupon_ids = CouponUsage.objects.filter(
        phone=phone
    ).values_list(
        "coupon_id",
        flat=True
    )

    coupons = coupons.exclude(
        id__in=used_coupon_ids
    )

    coupons = coupons.order_by("code")

    # -------------------------------------------------
    # RESPONSE
    # -------------------------------------------------

    data = []

    for coupon in coupons:

        if coupon.discount_type == "PERCENT":
            discount_text = f"{coupon.discount_value}% OFF"

        else:
            discount_text = f"₹{coupon.discount_value} OFF"

        data.append({
            "code": coupon.code,
            "description": coupon.description,
            "discount": discount_text,
            "min_order": float(coupon.min_order_value),
        })

    return JsonResponse({
        "success": True,
        "coupons": data
    })

from django.db.models import Sum, Avg
from django.contrib.auth.models import User

def delivery_dashboard(request):

    if not request.user.is_staff:
        return redirect("home")

    partner_id = request.GET.get("partner")

    orders = Order.objects.filter(status="DELIVERED").select_related("assigned_delivery")

    if partner_id:
        orders = orders.filter(assigned_delivery_id=partner_id)

    partners = User.objects.filter(
        delivery_orders__isnull=False
    ).distinct()

    total_orders = orders.count()

    total_distance = orders.aggregate(
        Sum("delivery_distance")
    )["delivery_distance__sum"] or 0

    total_payout = orders.aggregate(
        Sum("delivery_payout")
    )["delivery_payout__sum"] or 0

    avg_time = orders.aggregate(
        Avg("delivery_time_minutes")
    )["delivery_time_minutes__avg"] or 0

    context = {

        "orders": orders,
        "partners": partners,
        "selected_partner": partner_id,

        "total_orders": total_orders,
        "total_distance": round(total_distance,2),
        "total_payout": total_payout,
        "avg_time": round(avg_time,1)

    }

    return render(request,"delivery_dashboard.html",{
        **context,
        "show_navbar": False,
        "show_floating_cart": False
    })

from django.db.models import Sum, Count, F
from .models import Store, Category
from django.db.models import Sum
from datetime import timedelta
from django.db.models import Sum
from datetime import timedelta, datetime
from .models import Store, Category, Order


def store_dashboard(request):

    if not request.user.is_staff:
        return redirect("home")

    category_id = request.GET.get("category")
    store_id = request.GET.get("store")

    start_date = request.GET.get("start_date")
    end_date = request.GET.get("end_date")

    today = timezone.now().date()

    # Default weekly metrics
    if not start_date or not end_date:
        start_date = today - timedelta(days=7)
        end_date = today
    else:
        start_date = datetime.strptime(start_date, "%Y-%m-%d").date()
        end_date = datetime.strptime(end_date, "%Y-%m-%d").date()

    stores = Store.objects.all()

    if category_id:
        stores = stores.filter(category_id=category_id)

    if store_id:
        stores = stores.filter(id=store_id)

    store_data = []

    for store in stores:

        orders = Order.objects.filter(
            store=store,
            status="DELIVERED",
            created_at__date__range=(start_date, end_date)
        )

        sales = Decimal("0.00")

        for order in orders:

            for item in order.items.all():

                store_price = (
                    item.store_price
                    if item.store_price is not None
                    else item.price
                )

                sales += (
                    Decimal(store_price) * item.quantity
                )

        order_count = orders.count()

        from decimal import Decimal

        original_sales = Decimal(0)
        discount_sales = Decimal(0)

        for order in orders:

            for item in order.items.all():

                qty = item.quantity

                original_price = (
                    item.original_price
                    if item.original_price is not None
                    else item.price
                )

                store_price = (
                    item.store_price
                    if item.store_price is not None
                    else item.price
                )

                original_sales += (
                    Decimal(original_price) * qty
                )

                discount_sales += (
                    (
                        Decimal(original_price)
                        - Decimal(store_price)
                    ) * qty
                )

        platform_commission = Decimal("0")

        for order in orders:

            order_commission_percent = (
                Decimal(order.commission_percent or 0)
                / Decimal("100")
            )

            order_store_sales = Decimal("0")

            for item in order.items.all():

                qty = item.quantity

                store_price = (
                    item.store_price
                    if item.store_price is not None
                    else item.price
                )

                order_store_sales += (
                    Decimal(store_price) * qty
                )

            platform_commission += (
                order_store_sales *
                order_commission_percent
            )

        platform_earn = (
            platform_commission - discount_sales
        )

        store_payout = (
            original_sales - platform_commission
        )

        loss = discount_sales

        platform_earn = (
            platform_commission - discount_sales
        )

        store_payout = (
            original_sales - platform_commission
        )

        loss = discount_sales

        store_data.append({
            "store": store,
            "orders": order_count,
            "sales": round(sales,2),
            "original_sales": original_sales,
            "discount_sales": discount_sales,
            "loss": loss,
            "platform_earn": platform_earn,
            "payout": store_payout,
        })

    context = {
        "store_data": store_data,
        "categories": Category.objects.all(),
        "stores": Store.objects.all(),

        "selected_category": category_id,
        "selected_store": store_id,

        "start_date": start_date,
        "end_date": end_date
    }

    return render(request, "store_dashboard.html", {
        **context,
        "show_navbar": False,
        "show_floating_cart": False
    })


def faqs(request):
    return render(request, "faqs.html", {
        "show_navbar": False,
        "simple_navbar": False,
        "show_floating_cart": False,
    })

def return_policy(request):
    return render(request, "return_policy.html", {
        "show_navbar": False,
        "simple_navbar": False,
        "show_floating_cart": False,
    })

def delivery_info(request):
    return render(request, "delivery_info.html", {
        "show_navbar": False,
        "simple_navbar": False,
        "show_floating_cart": False,
    })

def privacy_policy(request):
    return render(request, "privacy_policy.html", {
        "show_floating_cart": False,
        "simple_navbar": False,
        "show_navbar": False
    })

def rider_login(request):

    # If already logged in as an active rider
    if request.user.is_authenticated:

        rider_profile = DeliveryPartnerProfile.objects.filter(
            user=request.user,
            is_active=True
        ).first()

        if rider_profile:
            return redirect("rider_dashboard")

    if request.method == "POST":

        username = request.POST.get(
            "username", ""
        ).strip()

        password = request.POST.get(
            "password", ""
        )

        user = authenticate(
            request,
            username=username,
            password=password
        )

        if user is None:
            return render(
                request,
                "rider_login.html",
                {
                    "error": "Invalid username or password."
                }
            )

        # Check whether this account belongs to a rider
        rider_profile = DeliveryPartnerProfile.objects.filter(
            user=user
        ).first()

        if not rider_profile:
            return render(
                request,
                "rider_login.html",
                {
                    "error": "This account is not registered as a delivery partner."
                }
            )

        if not rider_profile.is_active:
            return render(
                request,
                "rider_login.html",
                {
                    "error": "Your delivery partner account is inactive."
                }
            )

        login(request, user)

        return redirect("rider_dashboard")

    return render(
        request,
        "rider_login.html"
    )

@login_required
def rider_logout(request):
    logout(request)
    return redirect("rider_login")

from django.views.decorators.csrf import csrf_exempt
import json


from django.contrib.auth.decorators import login_required
from django.db.models import Sum

import logging
logger = logging.getLogger(__name__)

from django.http import HttpResponse
from django.contrib.auth.decorators import login_required
from django.db.models import Sum

@login_required
def rider_dashboard(request):

    # -----------------------------------------
    # VERIFY RIDER ACCOUNT
    # -----------------------------------------
    rider_profile = DeliveryPartnerProfile.objects.filter(
        user=request.user,
        is_active=True
    ).first()

    if not rider_profile:
        return HttpResponseForbidden("Rider account not active.")

    try:

        today = timezone.localdate()

        # -----------------------------------------
        # DATE FILTER
        # -----------------------------------------
        selected_period = request.GET.get("period", "today")

        valid_periods = ["today", "week", "month", "custom"]

        if selected_period not in valid_periods:
            selected_period = "today"

        start_date = today
        end_date = today

        if selected_period == "week":
            # Monday to today
            start_date = today - timedelta(days=today.weekday())

        elif selected_period == "month":
            # First day of current month to today
            start_date = today.replace(day=1)

        elif selected_period == "custom":

            start_date_input = request.GET.get("start_date", "")
            end_date_input = request.GET.get("end_date", "")

            try:
                start_date = datetime.strptime(
                    start_date_input, "%Y-%m-%d"
                ).date()

                end_date = datetime.strptime(
                    end_date_input, "%Y-%m-%d"
                ).date()

                if start_date > end_date:
                    start_date = today
                    end_date = today

            except (ValueError, TypeError):
                start_date = today
                end_date = today

        # -----------------------------------------
        # RIDER'S ALL-TIME ORDERS
        # -----------------------------------------
        rider_orders = Order.objects.filter(
            assigned_delivery=request.user
        )

        # -----------------------------------------
        # BASE ORDERS
        # -----------------------------------------
        rider_orders = Order.objects.filter(
            assigned_delivery=request.user
        )

        # -----------------------------------------
        # DASHBOARD ORDERS WITH DATE FILTER
        # Includes available orders + rider's orders
        # -----------------------------------------
        # -----------------------------------------
        # DASHBOARD ORDERS
        # Available orders only when rider is ON
        # Always show this rider's assigned orders
        # -----------------------------------------

        if rider_profile.is_available:

            pending_offer_order_ids = (
                RiderOrderOffer.objects
                .filter(
                    rider=request.user,
                    status="PENDING"
                )
                .values_list("order_id", flat=True)
            )

            available_orders_filter = Q(
                status__in=["REQUEST_SUBMITTED", "ACCEPTED", "PICKED_UP"],
                assigned_delivery__isnull=True,
                id__in=pending_offer_order_ids
            )

        else:

            available_orders_filter = Q(pk__in=[])


        dashboard_orders = (
            Order.objects
            .filter(
                available_orders_filter
                |
                Q(assigned_delivery=request.user),
                created_at__date__range=(start_date, end_date)
            )
            .select_related("store")
            .order_by("-created_at")
        )

        # Identify which displayed orders have a pending offer for this rider
        pending_offer_ids = set(
            RiderOrderOffer.objects.filter(
                rider=request.user,
                status="PENDING"
            ).values_list("order_id", flat=True)
        )

        # Attach pending-offer information to each order
        for order in dashboard_orders:
            order.has_pending_offer = order.id in pending_offer_ids

        # -----------------------------------------
        # STATISTICS — SAME FILTERED ORDERS
        # -----------------------------------------

        total_orders_count = dashboard_orders.count()

        ongoing_orders_count = dashboard_orders.exclude(
            status__in=[
                "DELIVERED",
                "FAILED",
                "CANCELLED"
            ]
        ).count()

        accepted_orders_count = dashboard_orders.filter(
            status="ACCEPTED"
        ).count()

        out_for_delivery_count = dashboard_orders.filter(
            status="OUT_FOR_DELIVERY"
        ).count()

        # -----------------------------------------
        # TOTAL DISTANCE
        # -----------------------------------------
        total_distance = (
            rider_orders
            .filter(status="DELIVERED")
            .aggregate(
                Sum("delivery_distance")
            )["delivery_distance__sum"] or 0
        )

        # -----------------------------------------
        # FINAL CONTEXT
        # -----------------------------------------
        context = {

            "rider_profile": rider_profile,

            "dashboard_orders": dashboard_orders,

            "total_orders_count": total_orders_count,

            "ongoing_orders_count": ongoing_orders_count,

            "accepted_orders_count": accepted_orders_count,

            "out_for_delivery_count": out_for_delivery_count,

            "selected_period": selected_period,

            "start_date": request.GET.get("start_date", ""),

            "end_date": request.GET.get("end_date", ""),

            "show_floating_cart": False,

            "simple_navbar": False,

            "show_navbar": False,

        }

        # -----------------------------------------
        # AJAX DASHBOARD REFRESH
        # -----------------------------------------
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":

            return render(
                request,
                "partials/rider_dashboard_refresh.html",
                context
            )

        # -----------------------------------------
        # NORMAL PAGE LOAD
        # -----------------------------------------
        return render(
            request,
            "rider_dashboard.html",
            context
        )

    except Exception:

        logger.exception("RIDER DASHBOARD ERROR")

        return HttpResponse(
            "Rider dashboard failed. Check logs."
        )

@login_required
@require_POST
def save_rider_fcm_token(request):

    from .models import RiderDeviceToken

    # Verify active rider account
    rider_profile = DeliveryPartnerProfile.objects.filter(
        user=request.user,
        is_active=True
    ).first()

    if not rider_profile:
        return JsonResponse({
            "success": False,
            "message": "Rider account not active."
        }, status=403)

    token = request.POST.get("token", "").strip()

    if not token:
        return JsonResponse({
            "success": False,
            "message": "FCM token is required."
        }, status=400)

    RiderDeviceToken.objects.update_or_create(
        token=token,
        defaults={
            "user": request.user,
            "is_active": True
        }
    )

    return JsonResponse({
        "success": True,
        "message": "Rider device registered successfully."
    })

@login_required
@require_POST
def toggle_rider_availability(request):

    rider_profile = DeliveryPartnerProfile.objects.filter(
        user=request.user,
        is_active=True
    ).first()

    if not rider_profile:
        return HttpResponseForbidden("Rider account not active.")

    rider_profile.is_available = not rider_profile.is_available

    rider_profile.save(update_fields=["is_available"])

    return redirect("rider_dashboard")


# =====================================================
# RIDER ORDER DETAILS
# =====================================================

@login_required
def rider_order_detail(request, order_id):

    # -----------------------------------------
    # VERIFY RIDER ACCOUNT
    # -----------------------------------------
    rider_profile = DeliveryPartnerProfile.objects.filter(
        user=request.user,
        is_active=True
    ).first()

    if not rider_profile:
        return HttpResponseForbidden("Rider account not active.")

    # -----------------------------------------
    # GET ORDER
    # -----------------------------------------
    from .models import RiderOrderOffer

    order = get_object_or_404(
        Order.objects
        .select_related("store")
        .prefetch_related(
            "items__product",
            "items__bundle"
        ),
        id=order_id
    )

    # Check whether this rider is assigned to the order
    is_assigned = (
        order.assigned_delivery_id == request.user.id
    )

    # Check whether this rider has a pending offer
    has_pending_offer = RiderOrderOffer.objects.filter(
        order=order,
        rider=request.user,
        status="PENDING"
    ).exists()

    # Allow access only to assigned riders or riders
    # who currently have a pending offer
    if not is_assigned and not has_pending_offer:
        return HttpResponseForbidden(
            "You are not authorized to view this order."
        )

    # -----------------------------------------
    # ORDER ITEMS
    # -----------------------------------------
    order_items = order.items.all()

    context = {
        "rider_profile": rider_profile,
        "order": order,
        "order_items": order_items,
        "has_pending_offer": has_pending_offer,
        "is_assigned": is_assigned,
        "show_floating_cart": False,
        "simple_navbar": True,
    }

    return render(
        request,
        "rider_order_detail.html",
        context
    )

from datetime import timedelta
from django.utils import timezone
from django.db.models import Sum
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import render


@login_required
def rider_earning(request):

    rider_profile = DeliveryPartnerProfile.objects.filter(
        user=request.user,
        is_active=True
    ).first()

    if not rider_profile:
        return HttpResponseForbidden("Rider account not active.")

    today = timezone.localdate()

    # Start of the current week (Monday)
    week_start = today - timedelta(days=today.weekday())

    # Start of the current month
    month_start = today.replace(day=1)

    # Only successfully delivered orders
    delivered_orders = Order.objects.filter(
        assigned_delivery=request.user,
        status="DELIVERED"
    )

    # Earnings calculations
    total_earnings = delivered_orders.aggregate(
        total=Sum("delivery_payout")
    )["total"] or 0

    today_earnings = delivered_orders.filter(
        created_at__date=today
    ).aggregate(
        total=Sum("delivery_payout")
    )["total"] or 0

    weekly_earnings = delivered_orders.filter(
        created_at__date__gte=week_start,
        created_at__date__lte=today
    ).aggregate(
        total=Sum("delivery_payout")
    )["total"] or 0

    monthly_earnings = delivered_orders.filter(
        created_at__date__gte=month_start,
        created_at__date__lte=today
    ).aggregate(
        total=Sum("delivery_payout")
    )["total"] or 0

    # Delivery statistics
    total_deliveries = delivered_orders.count()

    total_distance = delivered_orders.aggregate(
        total=Sum("delivery_distance")
    )["total"] or 0

    # Recent earnings history
    recent_earnings = delivered_orders.select_related(
        "store"
    ).order_by("-created_at")[:20]

    context = {
        "rider_profile": rider_profile,
        "total_earnings": total_earnings,
        "today_earnings": today_earnings,
        "weekly_earnings": weekly_earnings,
        "monthly_earnings": monthly_earnings,
        "total_deliveries": total_deliveries,
        "total_distance": round(total_distance, 2),
        "recent_earnings": recent_earnings,
        "show_floating_cart": False,
        "simple_navbar": True,
    }

    return render(
        request,
        "rider_earning.html",
        context
    )

def reward_referral_for_delivered_order(order):
    """
    Award ₹20 LOKA Money to the referrer when
    the referred customer's first order is delivered.

    Reward is protected against duplicate processing.
    """

    if order.status != "DELIVERED":
        return

    with transaction.atomic():

        referral = (
            CustomerReferral.objects
            .select_for_update()
            .filter(
                referred_customer__phone=order.phone,
                is_rewarded=False
            )
            .first()
        )

        if not referral:
            return

        # Make sure this is the referred customer's first
        # successfully delivered order.
        delivered_count = Order.objects.filter(
            phone=order.phone,
            status="DELIVERED"
        ).count()

        if delivered_count != 1:
            return

        # Get/create referrer's LOKA Money account
        account, created = LokaMoneyAccount.objects.get_or_create(
            customer=referral.referrer
        )

        account = (
            LokaMoneyAccount.objects
            .select_for_update()
            .get(id=account.id)
        )

        reward = referral.reward_amount

        account.balance += reward
        account.save(
            update_fields=["balance", "updated_at"]
        )

        LokaMoneyTransaction.objects.create(
            account=account,
            order=order,
            transaction_type=LokaMoneyTransaction.CREDIT,
            amount=reward,
            balance_after=account.balance,
            description="Referral reward"
        )

        referral.is_rewarded = True
        referral.rewarded_at = timezone.now()
        referral.save(
            update_fields=[
                "is_rewarded",
                "rewarded_at"
            ]
        )


def credit_loka_money(customer, amount, description, order=None):
    """
    Credit LOKA Money to a customer's account
    and create a transaction history record.
    """

    amount = Decimal(str(amount))

    if amount <= 0:
        raise ValueError(
            "LOKA Money credit amount must be greater than zero."
        )

    with transaction.atomic():

        account, created = (
            LokaMoneyAccount.objects.get_or_create(
                customer=customer
            )
        )

        account = (
            LokaMoneyAccount.objects
            .select_for_update()
            .get(id=account.id)
        )

        account.balance += amount

        account.save(
            update_fields=[
                "balance",
                "updated_at"
            ]
        )

        transaction_record = (
            LokaMoneyTransaction.objects.create(
                account=account,
                order=order,
                transaction_type=(
                    LokaMoneyTransaction.CREDIT
                ),
                amount=amount,
                balance_after=account.balance,
                description=description
            )
        )

    return transaction_record

def process_journey_reward(order):
    """
    Process a customer's My Journey reward after an order
    is successfully delivered.

    Milestones:
      1  -> ₹20 LOKA Money
      3  -> ₹20 coupon
      5  -> Existing free-delivery benefit
      7  -> ₹30 LOKA Money
      10 -> Existing free-delivery benefit
    """

    if order.status != "DELIVERED":
        return

    reward_config = {
        1: {
            "type": CustomerJourneyReward.LOKA_MONEY,
            "amount": Decimal("20.00"),
        },
        3: {
            "type": CustomerJourneyReward.COUPON,
            "amount": Decimal("20.00"),
        },
        5: {
            "type": CustomerJourneyReward.FREE_DELIVERY,
            "amount": Decimal("0.00"),
        },
        7: {
            "type": CustomerJourneyReward.LOKA_MONEY,
            "amount": Decimal("30.00"),
        },
        10: {
            "type": CustomerJourneyReward.FREE_DELIVERY,
            "amount": Decimal("0.00"),
        },
    }

    with transaction.atomic():

        # Lock the customer record to reduce the risk of
        # duplicate rewards from simultaneous order updates.
        customer = (
            Customer.objects
            .select_for_update()
            .filter(phone=order.phone)
            .first()
        )

        if not customer:
            return

        # Count only successfully delivered orders.
        delivered_count = Order.objects.filter(
            phone=order.phone,
            status="DELIVERED",
            created_at__date__gte=JOURNEY_START_DATE
        ).count()

        if delivered_count not in reward_config:
            return

        config = reward_config[delivered_count]

        # One reward record per customer per milestone.
        reward, created = (
            CustomerJourneyReward.objects.get_or_create(
                customer=customer,
                milestone_number=delivered_count,
                journey_start_date=JOURNEY_START_DATE,
                defaults={
                    "reward_type": config["type"],
                    "reward_amount": config["amount"],
                    "source_order": order,
                }
            )
        )

        # If this milestone has already been processed,
        # don't issue the reward again.
        if not created:
            return

        # -----------------------------------------
        # REWARD 1: LOKA MONEY
        # -----------------------------------------
        if config["type"] == CustomerJourneyReward.LOKA_MONEY:

            credit_loka_money(
                customer=customer,
                amount=config["amount"],
                description=(
                    f"My Journey reward - "
                    f"{delivered_count} delivered orders"
                ),
                order=order
            )

        # -----------------------------------------
        # REWARD 2: COUPON
        # -----------------------------------------
        elif config["type"] == CustomerJourneyReward.COUPON:

            coupon_code = (
                f"J{delivered_count}"
                f"{customer.phone[-4:]}"
                f"{secrets.token_hex(3).upper()}"
            )

            now = timezone.now()

            coupon = Coupon.objects.create(
                customer=customer,
                code=coupon_code,
                description=(
                    f"My Journey reward - "
                    f"₹{config['amount']} off"
                ),
                discount_type="FLAT",
                discount_value=config["amount"],
                min_order_value=Decimal("199.00"),
                max_discount=config["amount"],
                usage_limit=1,
                valid_from=now,
                valid_to=now + timedelta(days=7),
                is_active=True,
            )

            reward.coupon = coupon
            reward.save(update_fields=["coupon"])

        # -----------------------------------------
        # REWARD 3: FREE DELIVERY
        # -----------------------------------------
        elif config["type"] == CustomerJourneyReward.FREE_DELIVERY:

            # The existing checkout logic already applies
            # free delivery to the 5th and 10th orders.
            # Mark the milestone as used only after this
            # order has successfully been delivered.
            reward.status = CustomerJourneyReward.USED

            reward.save(update_fields=["status"])


def debit_loka_money(customer, amount, order):
    amount = Decimal(str(amount))

    if amount <= 0:
        return None

    with transaction.atomic():

        account = (
            LokaMoneyAccount.objects
            .select_for_update()
            .get(customer=customer)
        )

        if account.balance < amount:
            raise ValueError(
                "Insufficient LOKA Money balance."
            )

        account.balance -= amount

        account.save(
            update_fields=[
                "balance",
                "updated_at"
            ]
        )

        transaction_record = (
            LokaMoneyTransaction.objects.create(
                account=account,
                order=order,
                transaction_type=LokaMoneyTransaction.DEBIT,
                amount=amount,
                balance_after=account.balance,
                description="LOKA Money used on order"
            )
        )

    return transaction_record

def refund_loka_money(order, description="LOKA Money refund"):
    amount = Decimal(str(order.loka_money_used or 0))

    if amount <= Decimal("0.00"):
        return None

    with transaction.atomic():

        # Prevent duplicate LOKA Money refunds
        already_refunded = (
            LokaMoneyTransaction.objects
            .filter(
                order=order,
                transaction_type=LokaMoneyTransaction.REFUND
            )
            .exists()
        )

        if already_refunded:
            return None

        customer = Customer.objects.filter(
            phone=order.phone,
            is_active=True
        ).first()

        if not customer:
            raise ValueError(
                "Customer account not found for LOKA Money refund."
            )

        account = (
            LokaMoneyAccount.objects
            .select_for_update()
            .get(customer=customer)
        )

        account.balance += amount

        account.save(
            update_fields=[
                "balance",
                "updated_at"
            ]
        )

        transaction_record = (
            LokaMoneyTransaction.objects.create(
                account=account,
                order=order,
                transaction_type=LokaMoneyTransaction.REFUND,
                amount=amount,
                balance_after=account.balance,
                description=description
            )
        )

    return transaction_record

@login_required
@require_POST
def rider_update_status(request, order_id, new_status):

    is_ajax = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
    )

    def respond(success, message, status_code=200, order=None):
        if is_ajax:
            data = {
                "success": success,
                "message": message,
            }

            if order:
                data.update({
                    "order_id": order.id,
                    "status": order.status,
                    "status_display": order.get_status_display(),
                })

            return JsonResponse(data, status=status_code)

        if success:
            messages.success(request, message)
        else:
            messages.error(request, message)

        return redirect("rider_dashboard")

    # VERIFY RIDER
    rider_profile = DeliveryPartnerProfile.objects.filter(
        user=request.user,
        is_active=True
    ).first()

    if not rider_profile:
        return respond(False, "Rider account not active.", 403)

    # ALLOWED TRANSITIONS
    allowed_transitions = {
        "ACCEPTED": ["REQUEST_SUBMITTED", "ACCEPTED", "PICKED_UP"],
        "DECLINE": ["REQUEST_SUBMITTED"],
        "OUT_FOR_DELIVERY": ["ACCEPTED", "PICKED_UP"],
        "DELIVERED": ["OUT_FOR_DELIVERY"],
    }

    if new_status not in allowed_transitions:
        return respond(False, "Invalid status.", 400)

    try:
        with transaction.atomic():

            order = (
                Order.objects
                .select_for_update()
                .filter(id=order_id)
                .first()
            )

            if not order:
                return respond(False, "Order not found.", 404)


            # DECLINE ORDER OFFER
            if new_status == "DECLINE":

                from .models import RiderOrderOffer

                offer = (
                    RiderOrderOffer.objects
                    .select_for_update()
                    .filter(
                        order=order,
                        rider=request.user,
                        status="PENDING"
                    )
                    .first()
                )

                if (
                    order.status not in ["REQUEST_SUBMITTED", "ACCEPTED"]
                    or order.assigned_delivery_id is not None
                    or offer is None
                ):
                    return respond(
                        False,
                        "This order is no longer available to decline.",
                        400
                    )

                offer.status = "DECLINED"
                offer.declined_at = timezone.now()
                offer.next_notification_at = None

                offer.save(
                    update_fields=[
                        "status",
                        "declined_at",
                        "next_notification_at",
                    ]
                )

                # Do not change order status or assign this rider
                transaction.on_commit(
                    lambda: dispatch_order_to_next_rider(order)
                )

                return respond(
                    True,
                    f"You declined Order #{order.id}. Finding another rider.",
                    order=order
                )
            # ACCEPT NEW ORDER
            if new_status == "ACCEPTED":

                # Only the rider who received the pending offer can accept
                from .models import RiderOrderOffer

                offer = (
                    RiderOrderOffer.objects
                    .select_for_update()
                    .filter(
                        order=order,
                        rider=request.user,
                        status="PENDING"
                    )
                    .first()
                )

                if (
                    order.status not in ["REQUEST_SUBMITTED", "ACCEPTED", "PICKED_UP"]
                    or order.assigned_delivery_id is not None
                    or offer is None
                ):
                    messages.error(
                        request,
                        "This order is no longer available for acceptance."
                    )
                    return redirect("rider_dashboard")

                # Assign rider
                order.assigned_delivery = request.user
                order.delivery_partner_phone = rider_profile.phone

                # Mark offer accepted
                offer.status = "ACCEPTED"
                offer.accepted_at = timezone.now()
                offer.next_notification_at = None

                offer.save(
                    update_fields=[
                        "status",
                        "accepted_at",
                        "next_notification_at",
                    ]
                )

            # UPDATE ASSIGNED ORDER
            else:

                if order.assigned_delivery_id != request.user.id:
                    return respond(
                        False,
                        "This order is not assigned to you.",
                        403
                    )

                if order.status not in allowed_transitions[new_status]:
                    return respond(
                        False,
                        "Invalid order status transition.",
                        400
                    )

            if new_status != "ACCEPTED":
                order.status = new_status
            order.save()

        # DELIVERED REWARDS
        if new_status == "DELIVERED":
            reward_referral_for_delivered_order(order)
            process_journey_reward(order)

        return respond(
            True,
            f"Order #{order.id} updated successfully.",
            order=order
        )

    except Exception:
        logger.exception("RIDER ORDER STATUS UPDATE FAILED")

        return respond(
            False,
            "Unable to update order. Please try again.",
            500
        )

@login_required
@require_POST
def update_rider_location(request, order_id):

    # -----------------------------------------
    # VERIFY RIDER
    # -----------------------------------------
    rider_profile = DeliveryPartnerProfile.objects.filter(
        user=request.user,
        is_active=True
    ).first()

    if not rider_profile:
        return JsonResponse({
            "success": False,
            "message": "Rider account not active."
        }, status=403)

    # -----------------------------------------
    # GET ASSIGNED ORDER
    # -----------------------------------------
    order = get_object_or_404(
        Order,
        id=order_id,
        assigned_delivery=request.user,
        status="OUT_FOR_DELIVERY"
    )

    # -----------------------------------------
    # READ COORDINATES
    # -----------------------------------------
    try:

        if request.content_type == "application/json":

            data = json.loads(request.body)

            lat = float(data.get("lat"))
            lng = float(data.get("lng"))

        else:

            lat = float(request.POST.get("lat"))
            lng = float(request.POST.get("lng"))

        # Validate geographical coordinates.
        if not (
            math.isfinite(lat)
            and math.isfinite(lng)
            and -90 <= lat <= 90
            and -180 <= lng <= 180
        ):
            raise ValueError("Invalid coordinates")

    except (TypeError, ValueError, json.JSONDecodeError):

        return JsonResponse({
            "success": False,
            "message": "Invalid location coordinates."
        }, status=400)

    # -----------------------------------------
    # SAVE LOCATION
    # -----------------------------------------
    order.rider_latitude = lat
    order.rider_longitude = lng

    order.save(
        update_fields=[
            "rider_latitude",
            "rider_longitude"
        ]
    )

    return JsonResponse({
        "success": True,
        "message": "Location updated successfully."
    })


def get_rider_location(request, order_id):

    order = get_object_or_404(Order, id=order_id)

    if order.status != "OUT_FOR_DELIVERY":
        return JsonResponse({
            "success": False,
            "message": "Order is not out for delivery",
            "status": order.status
        })

    if order.rider_latitude is None or order.rider_longitude is None:
        return JsonResponse({
            "success": False,
            "message": "Waiting for rider's location…"
        })

    return JsonResponse({
        "success": True,
        "rider_lat": order.rider_latitude,
        "rider_lng": order.rider_longitude,
        "customer_lat": order.latitude,
        "customer_lng": order.longitude,
    })

from django.http import HttpResponseForbidden
from django.utils import timezone


def upi_payment(request):

    pending_id = request.GET.get("pending_id")
    payment_token = request.GET.get("payment_token")

    # =====================================================
    # 🔐 PAYMENT SESSION VALIDATION
    # =====================================================

    if not pending_id or not payment_token:
        return HttpResponseForbidden(
            "Invalid payment session."
        )

    pending = PendingOrder.objects.filter(
        id=pending_id,
        payment_token=payment_token,
        payment_method="UPI"
    ).first()

    if not pending:
        return HttpResponseForbidden(
            "Invalid payment session."
        )

    # =====================================================
    # ⏰ PAYMENT TOKEN EXPIRY
    # =====================================================

    if (
        pending.payment_token_expires_at
        and timezone.now() > pending.payment_token_expires_at
    ):
        return HttpResponseForbidden(
            "Payment session expired. Please start checkout again."
        )

    # =====================================================
    # 🔥 VERIFY RAZORPAY ORDER
    # =====================================================

    if not pending.razorpay_order_id:
        return HttpResponseForbidden(
            "Invalid Razorpay payment session."
        )

    # =====================================================
    # 🔐 CREATE CUSTOMER SESSION IN CHROME
    # =====================================================

    request.session["customer_phone"] = pending.phone

    # If customer exists, also store customer_id
    customer = Customer.objects.filter(
        phone=pending.phone
    ).first()

    if customer:
        request.session["customer_id"] = customer.id

    # Keep pending payment available in Chrome session
    request.session["pending_id"] = pending.id

    request.session.modified = True

    # =====================================================
    # PAGE CONTEXT
    # =====================================================

    context = {
        "razorpay_key": settings.RAZORPAY_KEY_ID,

        "amount": str(
            to_paise(pending.total)
        ),

        "razorpay_order_id": pending.razorpay_order_id,

        "display_amount": str(
            pending.total
        ),

        "customer_name": pending.customer_name,

        "phone": pending.phone,

        "pending_id": pending.id,

        "payment_token": str(
            pending.payment_token
        ),

        "show_floating_cart": False,

        "show_navbar": False,

        "simple_navbar": False,
    }

    print(
        "===================================="
    )
    print(
        "UPI PAYMENT PAGE"
    )
    print(
        "PENDING ID:",
        pending.id
    )
    print(
        "RAZORPAY ORDER:",
        pending.razorpay_order_id
    )
    print(
        "CUSTOMER PHONE:",
        pending.phone
    )
    print(
        "TOKEN VALID: YES"
    )
    print(
        "===================================="
    )

    return render(
        request,
        "upi_payment.html",
        context
    )

def download_app(request):
    return render(request, "download_app.html", {
        "show_navbar": False,
        "simple_navbar": False,
        "show_floating_cart": False,
    })

@require_POST
def submit_rating(request, order_id):

    try:
        order = Order.objects.get(id=order_id)

    except Order.DoesNotExist:

        return JsonResponse({
            "success": False,
            "message": "Order not found"
        })

    # -----------------------------------
    # SECURITY 1
    # ONLY DELIVERED ORDER
    # -----------------------------------

    if order.status != "DELIVERED":

        return JsonResponse({
            "success": False,
            "message": "Rating allowed only after delivery"
        })

    # -----------------------------------
    # SECURITY 2
    # SAME CUSTOMER ONLY
    # -----------------------------------

    customer_phone = request.session.get("customer_phone")

    if not customer_phone:

        return JsonResponse({
            "success": False,
            "message": "Login required"
        })

    if customer_phone != order.phone:

        return JsonResponse({
            "success": False,
            "message": "Unauthorized"
        })

    # -----------------------------------
    # SECURITY 3
    # ONE RATING PER ORDER
    # -----------------------------------

    if StoreRating.objects.filter(order=order).exists():

        return JsonResponse({
            "success": False,
            "message": "Rating already submitted"
        })

    # -----------------------------------
    # GET DATA
    # -----------------------------------

    rating = request.POST.get("rating")
    comment = request.POST.get("comment", "")

    if not rating:

        return JsonResponse({
            "success": False,
            "message": "Rating required"
        })

    rating = int(rating)

    if rating < 1 or rating > 5:

        return JsonResponse({
            "success": False,
            "message": "Invalid rating"
        })

    # -----------------------------------
    # CREATE RATING
    # -----------------------------------

    StoreRating.objects.create(
        order=order,
        store=order.store,
        customer_phone=customer_phone,
        rating=rating,
        comment=comment
    )

    # -----------------------------------
    # UPDATE STORE AVERAGE
    # -----------------------------------

    ratings = StoreRating.objects.filter(
        store=order.store
    )

    avg_rating = ratings.aggregate(
        Avg("rating")
    )["rating__avg"] or 0

    total_ratings = ratings.count()

    order.store.average_rating = round(avg_rating, 1)
    order.store.total_ratings = total_ratings

    order.store.save(update_fields=[
        "average_rating",
        "total_ratings"
    ])

    return JsonResponse({
        "success": True
    })

from rest_framework.decorators import api_view
from rest_framework.response import Response
import re

from .models import DeviceToken


@api_view(["POST"])
def save_fcm_token(request):

    try:

        # =========================
        # GET TOKEN
        # =========================
        token = str(
            request.data.get("token", "")
        ).strip()

        # =========================
        # GET PHONE (OPTIONAL)
        # =========================
        phone = str(
            request.data.get("phone", "")
        ).strip()

        # =========================
        # VALIDATE TOKEN
        # =========================
        if not token:

            return Response(
                {
                    "success": False,
                    "error": "Token missing"
                },
                status=400
            )

        # =========================
        # VALIDATE PHONE IF PROVIDED
        # =========================
        if phone:

            if not re.match(r"^[6-9]\d{9}$", phone):

                return Response(
                    {
                        "success": False,
                        "error": "Invalid phone number"
                    },
                    status=400
                )

        # =========================
        # FIND EXISTING DEVICE
        # =========================
        device = DeviceToken.objects.filter(
            token=token
        ).first()

        # =========================
        # EXISTING DEVICE
        # =========================
        if device:

            # ---------------------------------
            # Phone provided → update phone
            # ---------------------------------
            if phone:

                device.phone = phone

                device.save(
                    update_fields=["phone"]
                )

                print(
                    "✅ FCM TOKEN LINKED:",
                    "TOKEN =", token,
                    "PHONE =", phone
                )

                return Response(
                    {
                        "success": True,
                        "message": "Token linked with phone",
                        "created": False
                    },
                    status=200
                )

            # ---------------------------------
            # No phone → don't modify device
            # ---------------------------------
            print(
                "✅ FCM TOKEN EXISTS:",
                "TOKEN =", token,
                "PHONE =", device.phone
            )

            return Response(
                {
                    "success": True,
                    "message": "Token already exists",
                    "created": False
                },
                status=200
            )

        # =========================
        # NEW DEVICE
        # =========================
        device = DeviceToken.objects.create(
            token=token,
            phone=phone if phone else None
        )

        print(
            "✅ FCM TOKEN SAVED:",
            "TOKEN =", token,
            "PHONE =", phone if phone else "NULL"
        )

        return Response(
            {
                "success": True,
                "message": "Token saved successfully",
                "created": True
            },
            status=200
        )

    except Exception as e:

        print(
            "❌ SAVE FCM TOKEN ERROR:",
            str(e)
        )

        return Response(
            {
                "success": False,
                "error": "Failed to save FCM token"
            },
            status=500
        )


from django.contrib.admin.views.decorators import staff_member_required

@staff_member_required
def pending_orders_dashboard(request):

    pending_orders = PendingOrder.objects.order_by(
        "-created_at"
    )

    return render(
        request,
        "pending_orders_dashboard.html",
        {
            "pending_orders": pending_orders,
            "simple_navbar": False,
            "show_navbar": False,
            "show_floating_cart": False
        }
    )



def debug_view(view_func):

    def wrapper(request, *args, **kwargs):

        try:

            return view_func(request, *args, **kwargs)

        except Exception as e:

            print("\n🔥🔥🔥 SERVER ERROR 🔥🔥🔥")
            print("VIEW:", view_func.__name__)
            print(traceback.format_exc())

            logger.error(
                f"ERROR IN {view_func.__name__}",
                exc_info=True
            )

            return HttpResponse(
                f"""
                <h1>SERVER ERROR</h1>
                <pre>
{traceback.format_exc()}
                </pre>
                """,
                status=500
            )

    return wrapper

@staff_member_required
@debug_view
def income_expense_dashboard(request):

    DASHBOARD_START_DATE = date(2026, 12, 1)
    PREVIOUS_REMAINING = Decimal("23000.00")

    orders = Order.objects.exclude(
        status="CANCELLED"
    ).prefetch_related("items")

    expenses = Expense.objects.all().order_by(
        "-created_at"
    )

    # =========================
    # DATE FILTER
    # =========================

    from datetime import datetime

    today = timezone.localdate()

    DEFAULT_START_DATE = date(2026, 12, 1)

    start_date_input = request.GET.get(
        "start_date",
        DEFAULT_START_DATE.strftime("%Y-%m-%d")
    )

    end_date_input = request.GET.get(
        "end_date",
        today.strftime("%Y-%m-%d")
    )

    try:

        start_date = datetime.strptime(
            start_date_input,
            "%Y-%m-%d"
        ).date()

        end_date = datetime.strptime(
            end_date_input,
            "%Y-%m-%d"
        ).date()

        if start_date > end_date:
            start_date, end_date = end_date, start_date

    except (ValueError, TypeError):

        start_date = DEFAULT_START_DATE
        end_date = today

    # Prevent dates before dashboard launch
    start_date = max(start_date, DEFAULT_START_DATE)

    # Filter orders
    orders = orders.filter(
        created_at__date__gte=start_date,
        created_at__date__lte=end_date
    )

    # Filter expenses
    expenses = expenses.filter(
        created_at__date__gte=start_date,
        created_at__date__lte=end_date
    )

    # =========================
    # INCOME TOTALS
    # =========================

    total_store_sales = Decimal("0.00")
    total_loka_extra = Decimal("0.00")
    total_commission = Decimal("0.00")
    total_delivery_fee = Decimal("0.00")
    total_handling_fee = Decimal("0.00")
    payment_gateway_fee = Decimal("0.00")

    for order in orders:

        order_store_sales = Decimal("0.00")

        for item in order.items.all():

            quantity = Decimal(str(item.quantity or 0))

            store_price = (
                item.store_price
                if item.store_price is not None
                else (
                    item.original_price
                    if item.original_price is not None
                    else item.price
                )
            )

            store_price = Decimal(str(store_price or 0))

            order_store_sales += store_price * quantity

        total_store_sales += order_store_sales

        # Use saved order-level accounting values
        total_loka_extra += Decimal(
            str(order.total_loka_extra or 0)
        )

        total_commission += Decimal(
            str(order.commission_amount or 0)
        )

        total_delivery_fee += Decimal(
            str(order.delivery_fee or 0)
        )

        total_handling_fee += Decimal(
            str(order.handling_fee or 0)
        )

        payment_gateway_fee += Decimal(
            str(order.payment_gateway_fee or 0)
        )

        # =========================
    # TOTAL TURNOVER
    # =========================

    total_turnover = sum(
        (
            Decimal(str(order.subtotal or 0))
            for order in orders
        ),
        Decimal("0.00")
    )

    # =========================
    # TOTAL LOKA INCOME
    # =========================

    total_earned = (
        total_loka_extra
        + total_commission
        + total_delivery_fee
        + total_handling_fee
    )

    # =========================
    # EXPENSES
    # =========================

    manual_expense = sum(
        (
            Decimal(str(e.amount or 0))
            for e in expenses
        ),
        Decimal("0.00")
    )

    total_expense = (
        manual_expense + payment_gateway_fee
    )

    # =========================
    # TOTAL LOKA INCOME
    # =========================

    total_earned = (
        total_loka_extra
        + total_commission
        + total_delivery_fee
        + total_handling_fee
    )

    # =========================
    # REMAINING PROFIT
    # =========================

    remaining = (
        PREVIOUS_REMAINING
        + total_earned
        - total_expense
    )


    # =====================================================
    # TODAY'S ORDERWISE INCOME
    # =====================================================

    today = timezone.localdate()

    today_orders = (
        orders
        .prefetch_related("items")
        .order_by("-created_at")
    )

    today_order_income = []

    for order in today_orders:

        order_store_sales = Decimal("0.00")

        for item in order.items.all():

            quantity = Decimal(str(item.quantity or 0))

            store_price = (
                item.store_price
                if item.store_price is not None
                else (
                    item.original_price
                    if item.original_price is not None
                    else item.price
                )
            )

            store_price = Decimal(str(store_price or 0))

            order_store_sales += store_price * quantity

        order_commission = Decimal(
            str(order.commission_amount or 0)
        )

        order_loka_extra = Decimal(
            str(order.total_loka_extra or 0)
        )

        gateway_fee = Decimal(
            str(order.payment_gateway_fee or 0)
        )

        delivery = Decimal(str(order.delivery_fee or 0))
        handling = Decimal(str(order.handling_fee or 0))

        discount = (
            Decimal(str(order.discount or 0))
            + Decimal(str(order.store_offer_discount or 0))
        )

        loka_money_used = Decimal(
            str(order.loka_money_used or 0)
        )

        earned = (
            order_commission
            + order_loka_extra
            + delivery
            + handling
            - discount
            - loka_money_used
        )

        today_order_income.append({
            "order": order,
            "subtotal": Decimal(str(order.subtotal or 0)),
            "store_price": order_store_sales,
            "delivery": delivery,
            "handling": handling,
            "commission": order_commission,
            "loka_extra": order_loka_extra,
            "discount": discount,
            "loka_money_used": loka_money_used,
            "gateway_fee": gateway_fee,
            "earned": earned,
        })


    # =====================================================
    # CURRENT MONTH DAYWISE PROFIT
    # =====================================================


    monthly_orders = orders

    monthly_expenses = expenses

    monthly_daily_profit = {}

    current_date = start_date

    while current_date <= end_date:

        monthly_daily_profit[current_date] = {
            "date": current_date,
            "loka_extra": Decimal("0.00"),
            "commission": Decimal("0.00"),
            "delivery": Decimal("0.00"),
            "handling": Decimal("0.00"),
            "gross_income": Decimal("0.00"),
            "discount": Decimal("0.00"),
            "loka_money": Decimal("0.00"),
            "net_earned": Decimal("0.00"),
            "gateway_fee": Decimal("0.00"),
            "other_expenses": Decimal("0.00"),
            "total_expense": Decimal("0.00"),
            "profit": Decimal("0.00"),
        }

        current_date += timedelta(days=1)


    # =========================
    # DAILY ORDER INCOME
    # =========================

    for order in monthly_orders:

        order_date = timezone.localtime(
            order.created_at
        ).date()

        if order_date not in monthly_daily_profit:
            continue

        row = monthly_daily_profit[order_date]

        order_loka_extra = Decimal(
            str(order.total_loka_extra or 0)
        )

        order_commission = Decimal(
            str(order.commission_amount or 0)
        )

        order_delivery = Decimal(
            str(order.delivery_fee or 0)
        )

        order_handling = Decimal(
            str(order.handling_fee or 0)
        )

        order_discount = (
            Decimal(str(order.discount or 0))
            + Decimal(str(order.store_offer_discount or 0))
        )

        order_loka_money = Decimal(
            str(order.loka_money_used or 0)
        )

        order_gateway_fee = Decimal(
            str(order.payment_gateway_fee or 0)
        )

        order_gross_income = (
            order_loka_extra
            + order_commission
            + order_delivery
            + order_handling
        )

        order_net_earned = (
            order_gross_income
            - order_discount
            - order_loka_money
        )

        row["loka_extra"] += order_loka_extra
        row["commission"] += order_commission
        row["delivery"] += order_delivery
        row["handling"] += order_handling
        row["gross_income"] += order_gross_income
        row["discount"] += order_discount
        row["loka_money"] += order_loka_money
        row["net_earned"] += order_net_earned
        row["gateway_fee"] += order_gateway_fee


    # =========================
    # DAILY MANUAL EXPENSES
    # =========================

    for expense in monthly_expenses:

        expense_date = timezone.localtime(
            expense.created_at
        ).date()

        if expense_date not in monthly_daily_profit:
            continue

        monthly_daily_profit[expense_date][
            "other_expenses"
        ] += Decimal(str(expense.amount or 0))


    # =========================
    # FINAL DAILY PROFIT
    # =========================

    for row in monthly_daily_profit.values():

        row["total_expense"] = (
            row["gateway_fee"]
            + row["other_expenses"]
        )

        row["profit"] = (
            row["net_earned"]
            - row["total_expense"]
        )

    monthly_daily_profit = list(
        monthly_daily_profit.values()
    )
    # =========================
    # ADD EXPENSE
    # =========================

    if request.method == "POST":

        reason = request.POST.get("reason")
        amount = request.POST.get("amount")
        payment_method = request.POST.get(
            "payment_method"
        )
        notes = request.POST.get("notes")

        Expense.objects.create(
            reason=reason,
            amount=amount,
            payment_method=payment_method,
            notes=notes
        )

        return redirect(
            "income_expense_dashboard"
        )

    return render(
        request,
        "income_expense_dashboard.html",
        {
            "total_store_sales": total_store_sales,
            "today_order_income": today_order_income,
            "monthly_daily_profit": monthly_daily_profit,
            "total_loka_extra": total_loka_extra,
            "total_commission": total_commission,
            "total_delivery_fee": total_delivery_fee,
            "total_handling_fee": total_handling_fee,

            "total_earned": total_earned,
            "previous_remaining": PREVIOUS_REMAINING,
            "total_expense": total_expense,
            "remaining": remaining,
            "total_turnover": total_turnover,
            "payment_gateway_fee": payment_gateway_fee,

            "expenses": expenses,
            "start_date": start_date,
            "end_date": end_date,

            "simple_navbar": True,
            "show_navbar": False,
            "show_floating_cart": False
        }
    )

from django.db.models import Sum
from django.db.models import Count
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle
)
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.pagesizes import letter
from io import BytesIO

def store_orders_dashboard(request):

    stores = Store.objects.all()

    store_id = request.GET.get("store")
    start_date = request.GET.get("start_date")
    end_date = request.GET.get("end_date")

    orders = Order.objects.filter(
        status="DELIVERED"
    )

    selected_store = None

    if store_id:

        orders = orders.filter(
            store_id=store_id
        )

        selected_store = Store.objects.filter(
            id=store_id
        ).first()

    if start_date:

        orders = orders.filter(
            created_at__date__gte=start_date
        )

    if end_date:

        orders = orders.filter(
            created_at__date__lte=end_date
        )

    total_orders = orders.count()

    total_sales = Decimal("0.00")
    platform_fee = Decimal("0.00")

    all_orders = []
    serial = 1

    for order in orders.prefetch_related("items").order_by("accepted_at"):

        order_original_subtotal = Decimal("0.00")
        items = []

        for item in order.items.all():

            original_price = (
                item.original_price
                if item.original_price is not None
                else (
                    item.store_price
                    if item.store_price is not None
                    else item.price
                )
            )

            original_price = Decimal(str(original_price))

            order_original_subtotal += (
                original_price * item.quantity
            )

            items.append(
                f"{item.display_name} x {item.quantity}"
            )

        commission_rate = Decimal(
            str(order.commission_percent or 0)
        )

        order_platform_fee = (
            order_original_subtotal * commission_rate
        ) / Decimal("100")

        total_sales += order_original_subtotal
        platform_fee += order_platform_fee

        all_orders.append({
            "serial": serial,
            "date": order.accepted_at,
            "items": ", ".join(items),
            "subtotal": order_original_subtotal
        })

        serial += 1

    store_income = total_sales - platform_fee

    commission_percent = None

    if selected_store:
        commission_percent = selected_store.commission_percent

    return render(
        request,
        "store_orders_dashboard.html",
        {
            "stores": stores,
            "selected_store": selected_store,
            "start_date": start_date,
            "end_date": end_date,
            "total_orders": total_orders,
            "total_sales": total_sales,
            "commission_percent": commission_percent,
            "platform_fee": platform_fee,
            "store_income": store_income,
            "orders": all_orders,
            "simple_navbar": False,
            "show_navbar": False,
            "show_floating_cart": False
        }
    )

from io import BytesIO

from django.http import HttpResponse
from django.shortcuts import get_object_or_404

from django.db.models import Sum
from django.utils.timezone import localtime

from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle
)

from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.pagesizes import A4
from reportlab.platypus.flowables import KeepTogether

def store_orders_pdf(request):

    store_id = request.GET.get("store")
    start_date = request.GET.get("start_date")
    end_date = request.GET.get("end_date")

    orders = Order.objects.filter(
        status="DELIVERED"
    ).prefetch_related(
        "items",
        "items__product"
    )

    selected_store = None

    if store_id:

        orders = orders.filter(
            store_id=store_id
        )

        selected_store = Store.objects.filter(
            id=store_id
        ).first()

    if start_date:

        orders = orders.filter(
            created_at__date__gte=start_date
        )

    if end_date:

        orders = orders.filter(
            created_at__date__lte=end_date
        )

    orders = orders.order_by("accepted_at")

    # =====================================
    # KPI — ORIGINAL STORE PRICES
    # =====================================

    total_orders = orders.count()

    total_sales = Decimal("0.00")
    platform_fee = Decimal("0.00")

    for order in orders:

        order_original_subtotal = Decimal("0.00")

        for item in order.items.all():

            # Original store price before store discount
            original_price = (
                item.original_price
                if item.original_price is not None
                else (
                    item.store_price
                    if item.store_price is not None
                    else item.price
                )
            )

            original_price = Decimal(str(original_price))

            order_original_subtotal += (
                original_price * item.quantity
            )

        # Save for use in the PDF order table
        order.original_store_subtotal = order_original_subtotal

        total_sales += order_original_subtotal

        # Commission calculated on original store subtotal
        order_platform_fee = (
            order_original_subtotal *
            Decimal(str(order.commission_percent or 0))
        ) / Decimal("100")

        platform_fee += order_platform_fee

    store_income = total_sales - platform_fee

    commission_percent = None

    if selected_store:
        commission_percent = selected_store.commission_percent

    # =====================================
    # PDF SETUP
    # =====================================

    buffer = BytesIO()

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=20,
        leftMargin=20,
        topMargin=20,
        bottomMargin=20
    )

    styles = getSampleStyleSheet()

    # Marathi Font
    styles["Normal"].fontName = "Noto"
    styles["Heading1"].fontName = "Noto"

    elements = []

    # =====================================
    # TITLE
    # =====================================

    elements.append(

        Paragraph(
            "Store Orders Report",
            styles["Heading1"]
        )

    )

    elements.append(
        Spacer(1, 15)
    )

    # =====================================
    # STORE + DATE
    # =====================================

    store_name = (
        selected_store.name
        if selected_store
        else "All Stores"
    )

    date_range = (
        f"{start_date or '-'} to {end_date or '-'}"
    )

    elements.append(

        Paragraph(
            f"<b>Store:</b> {store_name}",
            styles["Normal"]
        )

    )

    elements.append(

        Paragraph(
            f"<b>Date Range:</b> {date_range}",
            styles["Normal"]
        )

    )

    elements.append(
        Spacer(1, 15)
    )

    # =====================================
    # KPI SECTION
    # =====================================

    elements.append(
        Paragraph(
            f"<b>Total Orders:</b> {total_orders}",
            styles["Normal"]
        )
    )

    elements.append(
        Paragraph(
            f"<b>Total Sales:</b> ₹{round(total_sales, 2)}",
            styles["Normal"]
        )
    )

    elements.append(
        Paragraph(
            f"<b>Commission:</b> {commission_percent}%",
            styles["Normal"]
        )
    )

    elements.append(
        Paragraph(
            f"<b>Platform Fee:</b> ₹{round(platform_fee, 2)}",
            styles["Normal"]
        )
    )

    elements.append(
        Paragraph(
            f"<b>Store Income:</b> ₹{round(store_income, 2)}",
            styles["Normal"]
        )
    )

    elements.append(
        Spacer(1, 20)
    )

    # =====================================
    # TABLE
    # =====================================

    data = [[

        Paragraph("<b>S.No</b>", styles["Normal"]),

        Paragraph("<b>Accepted Time</b>", styles["Normal"]),

        Paragraph("<b>Items</b>", styles["Normal"]),

        Paragraph("<b>Subtotal</b>", styles["Normal"])

    ]]

    serial = 1
    subtotal_total = Decimal("0.00")

    for order in orders:

        items_text = []

        for item in order.items.all():

            item_name = item.display_name

            items_text.append(
                f"{item_name} x {item.quantity}"
            )

        items_joined = ", ".join(items_text)

        accepted_time = "-"

        if order.accepted_at:

            accepted_time = localtime(
                order.accepted_at
            ).strftime(
                "%d-%m-%Y %I:%M %p"
            )

        data.append([

            Paragraph(
                str(serial),
                styles["Normal"]
            ),

            Paragraph(
                accepted_time,
                styles["Normal"]
            ),

            Paragraph(
                items_joined,
                styles["Normal"]
            ),

            Paragraph(
                f"₹{order.original_store_subtotal:.2f}",
                styles["Normal"]
            )

        ])

        subtotal_total += order.original_store_subtotal

        serial += 1

    # =====================================
    # TOTAL ROW
    # =====================================

    data.append([

        "",
        "",
        Paragraph(
            "<b>TOTAL</b>",
            styles["Normal"]
        ),

        Paragraph(
            f"<b>₹{round(subtotal_total, 2)}</b>",
            styles["Normal"]
        )

    ])

    # =====================================
    # TABLE WIDTHS
    # =====================================

    table = Table(

        data,

        colWidths=[
            45,
            120,
            280,
            80
        ],

        repeatRows=1

    )

    table.setStyle(TableStyle([

        # FONT
        ('FONTNAME', (0,0), (-1,-1), 'Noto'),

        # HEADER
        ('BACKGROUND', (0,0), (-1,0), colors.lightgrey),

        # GRID
        ('GRID', (0,0), (-1,-1), 0.5, colors.black),

        # ALIGN
        ('VALIGN', (0,0), (-1,-1), 'TOP'),

        ('ALIGN', (0,0), (0,-1), 'CENTER'),

        ('ALIGN', (3,0), (3,-1), 'CENTER'),

        # FONT SIZE
        ('FONTSIZE', (0,0), (-1,-1), 9),

        # PADDING
        ('TOPPADDING', (0,0), (-1,-1), 6),

        ('BOTTOMPADDING', (0,0), (-1,-1), 6),

    ]))

    elements.append(
        KeepTogether(table)
    )

    # =====================================
    # BUILD PDF
    # =====================================

    doc.build(elements)

    pdf = buffer.getvalue()

    buffer.close()

    response = HttpResponse(
        pdf,
        content_type="application/pdf"
    )

    response[
        "Content-Disposition"
    ] = (
        'attachment; '
        'filename="store_orders_report.pdf"'
    )

    return response

from django.db.models import (
    Count,
    Sum,
    Min,
    Max
)
from django.db.models.functions import TruncDate
from django.contrib.admin.views.decorators import staff_member_required

from django.http import JsonResponse
from django.utils import timezone


@staff_member_required
def orders_dashboard(request):

    start_date = request.GET.get("start")
    end_date = request.GET.get("end")

    orders = Order.objects.filter(
        status="DELIVERED"
    )

    if start_date:
        orders = orders.filter(
            created_at__date__gte=start_date
        )

    if end_date:
        orders = orders.filter(
            created_at__date__lte=end_date
        )

    # ==================================
    # KPI
    # ==================================

    total_orders = orders.count()

    total_sales = (
        orders.aggregate(
            total=Sum("total")
        )["total"]
        or 0
    )

    aov = round(
        total_sales / total_orders,
        2
    ) if total_orders else 0

    unique_customers = (
        orders.values("phone")
        .distinct()
        .count()
    )

    # ==================================
    # CUSTOMER FREQUENCY
    # ==================================

    customer_orders = (
        orders
        .values(
            "phone",
            "customer_name"
        )
        .annotate(
            order_count=Count("id")
        )
    )

    one_time = customer_orders.filter(
        order_count=1
    ).count()

    two_time = customer_orders.filter(
        order_count=2
    ).count()

    three_time = customer_orders.filter(
        order_count=3
    ).count()

    five_plus = customer_orders.filter(
        order_count__gte=5
    ).count()

    # ==================================
    # FIRST ORDER DATE
    # ==================================

    first_orders = {
        item["phone"]: item["first_order"].date()
        for item in (
            Order.objects
            .filter(status="DELIVERED")
            .values("phone")
            .annotate(
                first_order=Min("created_at")
            )
        )
    }

    # ==================================
    # DAILY SUMMARY
    # ==================================

    table_rows = []

    daily_stats = (
        orders
        .annotate(
            day=TruncDate("created_at")
        )
        .values("day")
        .annotate(
            total_orders=Count("id"),
            total_sales=Sum("total"),
            delivery_fee=Sum("delivery_fee"),
            handling_fee=Sum("handling_fee")
        )
        .order_by("-day")
    )

    for row in daily_stats:

        day = row["day"]

        day_orders = orders.filter(
            created_at__date=day
        )

        phones = list(
            day_orders
            .values_list(
                "phone",
                flat=True
            )
            .distinct()
        )

        new_customers = sum(
            1
            for phone in phones
            if first_orders.get(phone) == day
        )

        repeat_customers = (
            len(phones)
            - new_customers
        )

        sales = row["total_sales"] or 0

        table_rows.append({
            "date": day,
            "orders": row["total_orders"],
            "sales": sales,
            "aov": round(
                sales / row["total_orders"],
                2
            ) if row["total_orders"] else 0,
            "new_customers": new_customers,
            "repeat_customers": repeat_customers,
            "delivery_fee": row["delivery_fee"] or 0,
            "handling_fee": row["handling_fee"] or 0,
        })

    # ==================================
    # RFM ANALYSIS
    # ==================================

    customer_rfm = []

    customers = (
        orders
        .values(
            "phone",
            "customer_name"
        )
        .annotate(
            frequency=Count("id"),
            monetary=Sum("total"),
            last_order=Max("created_at")
        )
        .order_by("-monetary")
    )

    today = timezone.now().date()

    for customer in customers:

        recency = (
            today
            - customer["last_order"].date()
        ).days

        frequency = customer["frequency"]

        monetary = customer["monetary"]

        if recency <= 15 and frequency >= 5:
            segment = "Champion"

        elif frequency >= 3:
            segment = "Loyal"

        elif recency <= 30:
            segment = "New"

        elif recency > 90:
            segment = "Lost"

        else:
            segment = "At Risk"

        customer_rfm.append({
            "name": customer["customer_name"],
            "phone": customer["phone"],
            "recency": recency,
            "frequency": frequency,
            "monetary": monetary,
            "segment": segment,
        })

    champion_count = sum(
        1 for c in customer_rfm
        if c["segment"] == "Champion"
    )

    loyal_count = sum(
        1 for c in customer_rfm
        if c["segment"] == "Loyal"
    )

    new_count = sum(
        1 for c in customer_rfm
        if c["segment"] == "New"
    )

    atrisk_count = sum(
        1 for c in customer_rfm
        if c["segment"] == "At Risk"
    )

    lost_count = sum(
        1 for c in customer_rfm
        if c["segment"] == "Lost"
    )

    segment_filter = request.GET.get("rfm_segment", "")
    if segment_filter:
        customer_rfm = [
            c for c in customer_rfm
            if c["segment"] == segment_filter
        ]

    context = {
        "total_orders": total_orders,
        "total_sales": total_sales,
        "aov": aov,
        "unique_customers": unique_customers,

        "one_time": one_time,
        "two_time": two_time,
        "three_time": three_time,
        "five_plus": five_plus,

        "table_rows": table_rows,
        "customer_rfm": customer_rfm,
        "selected_segment": segment_filter,

        "start_date": start_date,
        "end_date": end_date,
        "show_navbar": False,
        "champion_count": champion_count,
        "loyal_count": loyal_count,
        "new_count": new_count,
        "atrisk_count": atrisk_count,
        "lost_count": lost_count,
        "simple_navbar": False,
        "show_navbar": False,
        "show_floating_cart": False
    }

    return render(
        request,
        "orders_dashboard.html",
        context
    )


@staff_member_required
def orders_dashboard_customers(request):

    segment = request.GET.get("segment")


    customers = (
        Order.objects
        .filter(
            status="DELIVERED"
        )
        .values(
            "customer_name",
            "phone"
        )
        .annotate(
            orders_count=Count("id"),
            total_spend=Sum("total")
        )
        .order_by("-orders_count")
    )

    if segment == "one":
        customers = customers.filter(
            orders_count=1
        )

    elif segment == "two":
        customers = customers.filter(
            orders_count=2
        )

    elif segment == "three":
        customers = customers.filter(
            orders_count=3
        )

    elif segment == "five":
        customers = customers.filter(
            orders_count__gte=5
        )

    return JsonResponse(
        list(customers),
        safe=False
    )


import traceback
import logging
from django.http import HttpResponse

logger = logging.getLogger(__name__)

def cross_sell_popup(request):
    try:
        cart = request.session.get(
            "cart",
            {
                "store_id": None,
                "items": {}
            }
        )

        subtotal = get_cart_details(cart)

        threshold = Decimal("249")

        remaining_cross_sell = max(
            Decimal("0"),
            threshold - subtotal
        )

        cross_sell_progress = min(
            100,
            (subtotal / threshold) * 100 if subtotal > 0 else 0
        )

        can_checkout_reward = subtotal >= threshold

        recommended_products = []

        if cart.get("store_id"):

            store = Store.objects.filter(
                id=cart["store_id"]
            ).first()

            if store:

                cart_product_ids = [
                    int(i)
                    for i in cart["items"]
                    if i.isdigit()
                ]

                recommended_products = (
                    Product.objects
                    .filter(
                        store=store,
                        is_active=True
                    )
                    .exclude(id__in=cart_product_ids)
                    .order_by("price")[:6]
                )

        cart_quantities = {
            int(k): v["quantity"]
            for k, v in cart["items"].items()
            if k.isdigit()
        }

        for product in recommended_products:
            product.cart_qty = cart_quantities.get(product.id, 0)

        return render(
            request,
            "cross_sell_popup.html",
            {
                "subtotal": subtotal,
                "remaining_cross_sell": remaining_cross_sell,
                "cross_sell_progress": cross_sell_progress,
                "can_checkout_reward": can_checkout_reward,
                "recommended_products": recommended_products,
            }
        )

    except Exception as e:

        print("\n" + "=" * 80)
        print("🚨 CROSS SELL POPUP ERROR")
        print("=" * 80)

        print("SESSION CART:")
        print(request.session.get("cart"))

        print("\nERROR TYPE:")
        print(type(e).__name__)

        print("\nERROR:")
        print(str(e))

        print("\nTRACEBACK:")
        traceback.print_exc()

        print("=" * 80 + "\n")

        logger.exception("CROSS SELL POPUP FAILED")

        return HttpResponse(
            f"""
            <h2>CROSS SELL POPUP ERROR</h2>
            <p><strong>{type(e).__name__}</strong></p>
            <pre>{traceback.format_exc()}</pre>
            """,
            status=500
        )


def replace_cart(request, product_id):

    product = get_object_or_404(Product, id=product_id)

    request.session["cart"] = {
        "store_id": product.store.id,
        "items": {
            str(product.id): {
                "quantity": 1
            }
        }
    }

    request.session.modified = True

    return JsonResponse({
        "success": True,
        "cart_count": 1
    })
from django.contrib.admin.views.decorators import staff_member_required
from django.http import JsonResponse
from django.shortcuts import render, get_object_or_404
from django.views.decorators.http import require_POST

from django.utils import timezone

import json
import logging
import traceback

from .models import NotificationCampaign, DeviceToken
from .notification_service import (
    send_bulk_notifications,
    duplicate_campaign,
    delete_campaign
)

logger = logging.getLogger(__name__)


# =====================================================
# DASHBOARD PAGE
# =====================================================

@staff_member_required
def customer_notifications_dashboard(request):

    logger.info("===== CUSTOMER NOTIFICATION DASHBOARD =====")

    try:

        context = {
            "total_customers": DeviceToken.objects.values("phone").distinct().count(),
            "active_devices": DeviceToken.objects.count(),
            "todays_campaigns": NotificationCampaign.objects.filter(
                created_at__date=timezone.localdate()
            ).count(),
            "total_campaigns": NotificationCampaign.objects.count(),
            "new_customers": 0,
            "repeat_customers": 0,
            "inactive_customers": 0,
            "invalid_tokens": 0,
        }

        return render(
            request,
            "admin/customer_notifications.html",
            context
        )

    except Exception:

        logger.exception("CUSTOMER DASHBOARD FAILED")

        print("=" * 80)
        print("CUSTOMER DASHBOARD ERROR")
        traceback.print_exc()
        print("=" * 80)

        raise


# =====================================================
# DASHBOARD AJAX
# =====================================================
from .notification_service import (
            get_new_customers,
            get_repeat_customers,
            get_inactive_customers,
        )
@staff_member_required
def notification_dashboard_data(request):

    logger.info("===== DASHBOARD DATA REQUEST =====")

    try:

        data = {
            "total_customers": DeviceToken.objects.values("phone").distinct().count(),
            "active_devices": DeviceToken.objects.count(),
            "todays_campaigns": NotificationCampaign.objects.filter(
                created_at__date=timezone.localdate()
            ).count(),
            "total_campaigns": NotificationCampaign.objects.count(),

            "new_customers": get_new_customers().count(),
            "repeat_customers": get_repeat_customers().count(),
            "inactive_customers": get_inactive_customers().count(),

            # Count invalid tokens only if you later add such a field.
            "invalid_tokens": 0,
        }

        logger.info(data)

        return JsonResponse(data)

    except Exception:

        logger.exception("DASHBOARD DATA FAILED")

        print("=" * 80)
        print("DASHBOARD DATA ERROR")
        traceback.print_exc()
        print("=" * 80)

        return JsonResponse({
            "success": False,
            "message": "Dashboard failed."
        }, status=500)


# =====================================================
# SEND NOTIFICATION
# =====================================================

@staff_member_required
@require_POST
def send_notification(request):
    logger.info("===== SEND NOTIFICATION =====")

    try:
        data = json.loads(request.body)

        title = data.get("title", "").strip()
        message = data.get("message", "").strip()
        audience = data.get("audience", "").strip()
        phone = data.get("phone")
        high_priority = data.get("high_priority", False)
        save_history = data.get("save_history", True)

        if not title or not message or not audience:
            return JsonResponse({
                "success": False,
                "message": "Title, message, and audience are required.",
            }, status=400)

        valid_audiences = {
            "all", "new", "repeat", "inactive", "phone"
        }

        if audience not in valid_audiences:
            return JsonResponse({
                "success": False,
                "message": "Invalid notification audience.",
            }, status=400)

        if audience == "phone" and not phone:
            return JsonResponse({
                "success": False,
                "message": "Phone number is required.",
            }, status=400)

        with transaction.atomic():
            campaign = NotificationCampaign.objects.create(
                title=title,
                message=message,
                audience=audience,
                phone=phone,
                high_priority=high_priority,
                save_history=save_history,
                status="sending",
                total_recipients=0,
                created_by=request.user,
            )

            job = NotificationJob.objects.create(
                campaign=campaign,
                status="pending",
            )

        logger.info(
            "Notification campaign %s queued as job %s.",
            campaign.id,
            job.id,
        )

        return JsonResponse({
            "success": True,
            "queued": True,
            "campaign_id": campaign.id,
            "job_id": job.id,
            "total": 0,
            "successful": 0,
            "failed": 0,
            "message": "Notification campaign queued for processing.",
        }, status=202)

    except json.JSONDecodeError:
        return JsonResponse({
            "success": False,
            "message": "Invalid JSON request.",
        }, status=400)

    except Exception:
        logger.exception("SEND NOTIFICATION FAILED")

        return JsonResponse({
            "success": False,
            "message": "Could not queue the notification campaign.",
        }, status=500)


# =====================================================
# HISTORY
# =====================================================

@staff_member_required
def notification_history(request):

    logger.info("===== HISTORY REQUEST =====")

    try:

        campaigns = NotificationCampaign.objects.all()[:100]

        data = []

        for c in campaigns:

            data.append({

                "id": c.id,
                "title": c.title,
                "audience": c.audience,
                "status": c.status,
                "total": c.total_recipients,
                "successful": c.successful,
                "failed": c.failed,
                "high_priority": c.high_priority,
                "created_at": c.created_at.strftime("%d %b %Y %I:%M %p")

            })

        logger.info(f"Loaded {len(data)} campaigns")

        return JsonResponse(data, safe=False)

    except Exception:

        logger.exception("HISTORY FAILED")

        print("=" * 80)
        print("HISTORY ERROR")
        traceback.print_exc()
        print("=" * 80)

        return JsonResponse({
            "success": False
        }, status=500)


# =====================================================
# DETAIL
# =====================================================

@staff_member_required
def notification_detail(request, pk):

    logger.info(f"Notification Detail: {pk}")

    try:

        campaign = get_object_or_404(
            NotificationCampaign,
            pk=pk
        )

        return JsonResponse({

            "id": campaign.id,
            "title": campaign.title,
            "message": campaign.message,
            "audience": campaign.audience,
            "phone": campaign.phone,
            "high_priority": campaign.high_priority,
            "save_history": campaign.save_history,
            "status": campaign.status

        })

    except Exception:

        logger.exception("DETAIL FAILED")

        print("=" * 80)
        print("DETAIL ERROR")
        traceback.print_exc()
        print("=" * 80)

        raise


# =====================================================
# DUPLICATE
# =====================================================

@staff_member_required
@require_POST
def duplicate_notification_view(request, pk):

    logger.info(f"Duplicate Campaign: {pk}")

    try:

        campaign = get_object_or_404(
            NotificationCampaign,
            pk=pk
        )

        campaign = duplicate_campaign(campaign)

        return JsonResponse({

            "success": True,
            "id": campaign.id

        })

    except Exception:

        logger.exception("DUPLICATE FAILED")

        print("=" * 80)
        print("DUPLICATE ERROR")
        traceback.print_exc()
        print("=" * 80)

        return JsonResponse({
            "success": False
        }, status=500)


# =====================================================
# DELETE
# =====================================================

@staff_member_required
@require_POST
def delete_notification_view(request, pk):

    logger.info(f"Delete Campaign: {pk}")

    try:

        campaign = get_object_or_404(
            NotificationCampaign,
            pk=pk
        )

        delete_campaign(campaign)

        return JsonResponse({

            "success": True

        })

    except Exception:

        logger.exception("DELETE FAILED")

        print("=" * 80)
        print("DELETE ERROR")
        traceback.print_exc()
        print("=" * 80)

        return JsonResponse({
            "success": False
        }, status=500)

from django.contrib import messages
from django.db import IntegrityError
from django.shortcuts import get_object_or_404, redirect, render

from .forms import ComplaintForm
from .models import Complaint, ComplaintPhoto, Order


def file_complaint(request, order_id):

    order = get_object_or_404(
        Order,
        id=order_id
    )

    # -----------------------------------------
    # Complaint only after delivery
    # -----------------------------------------

    if order.status != "DELIVERED":

        messages.error(
            request,
            "You can file a complaint only after your order is delivered."
        )

        return redirect(
            "order_tracking",
            order.id
        )

    # -----------------------------------------
    # One complaint per order
    # -----------------------------------------

    existing_complaint = Complaint.objects.filter(
        order=order
    ).first()

    if existing_complaint:

        return redirect(
            "complaint_success",
            complaint_id=existing_complaint.id
        )

    # -----------------------------------------
    # POST
    # -----------------------------------------

    if request.method == "POST":

        form = ComplaintForm(
            request.POST,
            request.FILES
        )

        if form.is_valid():

            try:

                complaint = form.save(
                    commit=False
                )

                # These values come from the order.
                # Customer does NOT enter them manually.

                complaint.order = order
                complaint.store = order.store
                complaint.customer_name = order.customer_name
                complaint.phone = order.phone
                complaint.delivery_partner = order.assigned_delivery

                complaint.save()

                # -----------------------------------------
                # Save optional photo
                # -----------------------------------------

                photo = form.cleaned_data.get("photo")

                if photo:

                    ComplaintPhoto.objects.create(
                        complaint=complaint,
                        image=photo
                    )

                messages.success(
                    request,
                    "Your complaint has been submitted successfully."
                )

                return redirect(
                    "complaint_success",
                    complaint_id=complaint.id
                )

            except IntegrityError:

                # Protect against two submissions happening
                # at almost exactly the same time.

                existing_complaint = Complaint.objects.filter(
                    order=order
                ).first()

                if existing_complaint:

                    return redirect(
                        "complaint_success",
                        complaint_id=existing_complaint.id
                    )

                messages.error(
                    request,
                    "We could not submit your complaint. Please try again."
                )

    else:

        form = ComplaintForm()

    return render(
        request,
        "complaint_form.html",
        {
            "form": form,
            "order": order,
            "show_navbar": False,
            "simple_navbar": False,
            "show_floating_cart": False,
        }
    )


def complaint_success(request, complaint_id):

    complaint = get_object_or_404(
        Complaint,
        id=complaint_id
    )

    return render(
        request,
        "complaint_success.html",
        {
            "complaint": complaint,
            "show_navbar": False,
            "simple_navbar": False,
            "show_floating_cart": False,
        }
    )


def complaint_detail(request, complaint_id):

    complaint = get_object_or_404(
        Complaint.objects.select_related(
            "order",
            "store"
        ).prefetch_related(
            "photos"
        ),
        id=complaint_id
    )

    # -----------------------------------------
    # CUSTOMER ACCESS CHECK
    # -----------------------------------------

    customer_phone = str(
        request.session.get("customer_phone", "")
    ).strip()

    if not customer_phone:
        messages.error(
            request,
            "Please access your complaint from your order."
        )

        return redirect(
            "order_tracking",
            complaint.order.id
        )

    if customer_phone != str(complaint.phone).strip():

        messages.error(
            request,
            "You are not authorized to view this complaint."
        )

        return redirect(
            "order_tracking",
            complaint.order.id
        )

    # -----------------------------------------
    # STATUS INFORMATION
    # -----------------------------------------

    status_steps = [
        {
            "key": "NEW",
            "label": "Complaint Submitted",
            "description": "Your complaint has been received."
        },
        {
            "key": "UNDER_REVIEW",
            "label": "Under Review",
            "description": "Our support team is reviewing the issue."
        },
        {
            "key": "RESOLVED",
            "label": "Resolved",
            "description": "The complaint has been resolved."
        },
    ]

    status_order = [
        "NEW",
        "UNDER_REVIEW",
        "RESOLVED",
    ]

    current_status = complaint.status

    # Treat these as completed/terminal states
    # for the customer-facing timeline.

    if current_status == "CLOSED":
        current_position = 2

    elif current_status == "REJECTED":
        current_position = 1

    elif current_status == "WAITING_RESTAURANT":
        current_position = 1

    elif current_status == "WAITING_DELIVERY":
        current_position = 1

    elif current_status in status_order:
        current_position = status_order.index(
            current_status
        )

    else:
        current_position = 0

    return render(
        request,
        "complaint_detail.html",
        {
            "complaint": complaint,
            "status_steps": status_steps,
            "current_position": current_position,
            "show_navbar": False,
            "simple_navbar": False,
            "show_floating_cart": False,
        }
    )


@require_POST
def save_customer_note(request):

    note = request.POST.get("note", "").strip()

    # Limit note length for safety
    note = note[:500]

    cart = request.session.get(
        "cart",
        {
            "store_id": None,
            "items": {}
        }
    )

    cart["customer_note"] = note

    request.session["cart"] = cart
    request.session.modified = True

    return JsonResponse({
        "success": True
    })


# ============================================================
# CUSTOMER AUTHENTICATION
# ============================================================

logger = logging.getLogger(__name__)


def normalize_customer_phone(phone):
    """
    Convert a customer phone number into the format:
    10-digit Indian mobile number.
    """
    phone = (phone or "").strip()

    # Remove spaces, hyphens, etc.
    phone = "".join(ch for ch in phone if ch.isdigit())

    # Convert +91XXXXXXXXXX / 91XXXXXXXXXX to XXXXXXXXXX
    if phone.startswith("91") and len(phone) == 12:
        phone = phone[2:]

    return phone


def get_logged_in_customer(request):
    """
    Return the currently logged-in LOKA customer.
    """
    customer_id = request.session.get("customer_id")

    if not customer_id:
        return None

    return Customer.objects.filter(
        id=customer_id,
        is_active=True
    ).first()

MAX_SAVED_ADDRESSES = 2

def save_customer_delivery_address(
    customer, name, phone, address, latitude, longitude,
    edit_address_id=None
):
    if not customer:
        return

    # EDIT MODE: update the chosen saved address
    if edit_address_id:
        existing = CustomerAddress.objects.filter(
            id=edit_address_id, customer=customer
        ).first()
        if existing:
            existing.full_name = name
            existing.phone = phone
            existing.address = address
            existing.latitude = latitude
            existing.longitude = longitude
            existing.save(update_fields=[
                "full_name", "phone", "address",
                "latitude", "longitude", "updated_at"
            ])
            return

    # Same address already saved? just refresh it
    existing = CustomerAddress.objects.filter(
        customer=customer, address=address,
        latitude=latitude, longitude=longitude
    ).first()
    if existing:
        existing.full_name = name
        existing.phone = phone
        existing.save(update_fields=["full_name", "phone", "updated_at"])
        return

    has_default = CustomerAddress.objects.filter(
        customer=customer, is_default=True
    ).exists()
    count = CustomerAddress.objects.filter(customer=customer).count()

    CustomerAddress.objects.create(
        customer=customer,
        label="Home" if count == 0 else "Other",
        full_name=name, phone=phone, address=address,
        latitude=latitude, longitude=longitude,
        is_default=not has_default
    )

    # Keep only the latest MAX_SAVED_ADDRESSES (never delete the default)
    extra = (
        CustomerAddress.objects
        .filter(customer=customer)
        .order_by("id")
    )
    while extra.count() > MAX_SAVED_ADDRESSES:
        oldest = extra.filter(is_default=False).first()
        if not oldest:
            break
        oldest.delete()


def save_pending_order_address(pending, customer):
    """Used by the Razorpay webhook and payment_success."""
    data = pending.cart_data or {}
    if not customer or data.get("used_saved_address"):
        return
    save_customer_delivery_address(
        customer=customer,
        name=pending.customer_name,
        phone=pending.phone,
        address=pending.address,
        latitude=pending.latitude,
        longitude=pending.longitude,
        edit_address_id=data.get("address_edit_id"),
    )


def loka_money_data(request):

    customer = get_logged_in_customer(request)

    if not customer:
        return JsonResponse(
            {
                "success": False,
                "message": "Please login to view LOKA Money."
            },
            status=401
        )

    account = (
        LokaMoneyAccount.objects
        .filter(customer=customer)
        .first()
    )

    if not account:
        return JsonResponse({
            "success": True,
            "balance": "0.00",
            "transactions": []
        })

    transactions = (
        LokaMoneyTransaction.objects
        .filter(account=account)
        .select_related("order")
        .order_by("-created_at")[:10]
    )

    transaction_data = []

    for item in transactions:

        transaction_data.append({
            "type": item.transaction_type,
            "amount": str(item.amount),
            "balance_after": str(item.balance_after),
            "description": item.description,
            "created_at": item.created_at.strftime(
                "%d %b %Y, %I:%M %p"
            ),
            "order_id": item.order_id
        })

    return JsonResponse({
        "success": True,
        "balance": str(account.balance),
        "transactions": transaction_data
    })


def customer_login(request):
    """
    Display the LOKA customer login page.
    """

    # Already logged in?
    customer = get_logged_in_customer(request)

    if customer:
        return redirect("home")

    return render(
        request,
        "customer_login.html"
    )


def send_login_otp(request):
    """
    Generate and send LOKA customer login OTP
    through FAST2SMS WhatsApp API.
    """

    if request.method != "POST":
        return JsonResponse(
            {
                "success": False,
                "message": "Invalid request."
            },
            status=405
        )

    phone = normalize_customer_phone(
        request.POST.get("phone")
    )

    # --------------------------------------------------------
    # Validate Indian mobile number
    # --------------------------------------------------------

    if not phone or len(phone) != 10:
        return JsonResponse(
            {
                "success": False,
                "message": (
                    "Please enter a valid "
                    "10-digit mobile number."
                )
            },
            status=400
        )

    if phone[0] not in "6789":
        return JsonResponse(
            {
                "success": False,
                "message": (
                    "Please enter a valid "
                    "Indian mobile number."
                )
            },
            status=400
        )

    # ============================================================
    # GOOGLE PLAY REVIEWER LOGIN
    # ============================================================

    if (
        settings.GOOGLE_REVIEW_PHONE
        and phone == settings.GOOGLE_REVIEW_PHONE
    ):
        customer = (
            Customer.objects
            .filter(phone=phone, is_active=True)
            .first()
        )

        if not customer:
            logger.error(
                "Google Play reviewer account does not exist: %s",
                phone
            )

            return JsonResponse(
                {
                    "success": False,
                    "message": "Review account is not configured correctly."
                },
                status=500
            )

        # Store phone in session so the existing OTP page works
        request.session["pending_login_phone"] = phone
        request.session.modified = True

        return JsonResponse(
            {
                "success": True,
                "message": "OTP sent successfully.",
                "phone": phone,
                "review_account": True
            }
        )

    # --------------------------------------------------------
    # Check recent OTP
    # --------------------------------------------------------

    latest_otp = (
        CustomerOTP.objects
        .filter(
            phone=phone,
            purpose="LOGIN"
        )
        .order_by("-created_at")
        .first()
    )

    # ========================================================
    # 6-HOUR OTP LIMIT
    # ========================================================

    if latest_otp and latest_otp.resend_count >= LOGIN_OTP_MAX_SENDS - 1:

        block_until = (
            latest_otp.created_at
            + timedelta(hours=LOGIN_OTP_BLOCK_HOURS)
        )

        now = timezone.now()

        if now < block_until:

            remaining_seconds = int(
                (block_until - now).total_seconds()
            )

            remaining_hours = remaining_seconds // 3600

            remaining_minutes = (
                remaining_seconds % 3600
            ) // 60

            if remaining_hours > 0:
                wait_message = (
                    f"{remaining_hours} hour(s) "
                    f"{remaining_minutes} minute(s)"
                )
            else:
                wait_message = (
                    f"{remaining_minutes} minute(s)"
                )

            return JsonResponse(
                {
                    "success": False,
                    "message": (
                        "Maximum OTP limit reached. "
                        f"Please try again after {wait_message}."
                    ),
                    "otp_blocked": True,
                    "retry_after": remaining_seconds
                },
                status=429
            )

        # ----------------------------------------------------
        # 6 HOURS PASSED → RESET OTP COUNTER
        # ----------------------------------------------------

        latest_otp = None


    # ========================================================
    # 30-SECOND COOLDOWN
    # ========================================================

    if latest_otp:

        seconds_since_creation = (
            timezone.now() -
            latest_otp.created_at
        ).total_seconds()

        if seconds_since_creation < LOGIN_OTP_COOLDOWN_SECONDS:

            remaining = max(
                1,
                int(
                    LOGIN_OTP_COOLDOWN_SECONDS
                    - seconds_since_creation
                )
            )

            return JsonResponse(
                {
                    "success": False,
                    "message": (
                        f"Please wait {remaining} "
                        "seconds before requesting "
                        "another OTP."
                    )
                },
                status=429
            )

    # --------------------------------------------------------
    # Generate OTP
    # --------------------------------------------------------

    otp = str(
        random.randint(100000, 999999)
    )

    expires_at = (
        timezone.now() +
        timedelta(minutes=5)
    )

    # --------------------------------------------------------
    # Determine send count
    # --------------------------------------------------------

    send_count = 0

    if latest_otp:
        send_count = latest_otp.resend_count + 1

    # --------------------------------------------------------
    # Create new OTP
    # --------------------------------------------------------

    new_otp = CustomerOTP.objects.create(
        phone=phone,
        otp=make_password(otp),
        purpose="LOGIN",
        expires_at=expires_at,
        resend_count=send_count
    )

    # --------------------------------------------------------
    # Send OTP through WhatsApp
    # --------------------------------------------------------

    whatsapp_response = send_whatsapp_login_otp(
        phone,
        otp
    )

    # --------------------------------------------------------
    # WhatsApp failure
    # --------------------------------------------------------

    if whatsapp_response is None:
        logger.error(
            "WhatsApp OTP request failed for %s",
            phone
        )

        new_otp.delete()

        return JsonResponse(
            {
                "success": False,
                "message": (
                    "Unable to send OTP right now. "
                    "Please try again."
                )
            },
            status=500
        )

    if not whatsapp_response.ok:
        logger.error(
            "WhatsApp OTP failed | Status=%s | Response=%s",
            whatsapp_response.status_code,
            whatsapp_response.text
        )

        new_otp.delete()

        return JsonResponse(
            {
                "success": False,
                "message": (
                    "Unable to send OTP right now. "
                    "Please try again."
                )
            },
            status=502
        )

    # --------------------------------------------------------
    # Invalidate previous unused OTP
    # --------------------------------------------------------

    CustomerOTP.objects.filter(
        phone=phone,
        purpose="LOGIN",
        is_used=False
    ).exclude(
        id=new_otp.id
    ).update(
        is_used=True
    )

    # --------------------------------------------------------
    # Store phone in session
    # --------------------------------------------------------

    request.session["pending_login_phone"] = phone
    request.session.modified = True

    # --------------------------------------------------------
    # SUCCESS
    # --------------------------------------------------------

    return JsonResponse(
        {
            "success": True,
            "message": "OTP sent successfully.",
            "phone": phone
        }
    )

def verify_login_otp(request):
    """
    Verify customer's login OTP.
    """

    if request.method != "POST":
        return JsonResponse(
            {
                "success": False,
                "message": "Invalid request."
            },
            status=405
        )

    # --------------------------------------------------------
    # Get phone from server-side session
    # --------------------------------------------------------
    phone = request.session.get("pending_login_phone")

    if not phone:
        return JsonResponse(
            {
                "success": False,
                "message": (
                    "Your login session has expired. "
                    "Please request a new OTP."
                )
            },
            status=400
        )

    phone = normalize_customer_phone(phone)

    entered_otp = (
        request.POST.get("otp") or ""
    ).strip()

    # --------------------------------------------------------
    # Basic validation
    # --------------------------------------------------------

    if len(phone) != 10:
        return JsonResponse(
            {
                "success": False,
                "message": "Invalid mobile number."
            },
            status=400
        )

    if not entered_otp.isdigit() or len(entered_otp) != 6:
        return JsonResponse(
            {
                "success": False,
                "message": "Please enter the 6-digit OTP."
            },
            status=400
        )

    # ============================================================
    # GOOGLE PLAY REVIEWER LOGIN
    # ============================================================

    if (
        settings.GOOGLE_REVIEW_PHONE
        and phone == settings.GOOGLE_REVIEW_PHONE
        and settings.GOOGLE_REVIEW_OTP
        and secrets.compare_digest(
            entered_otp,
            settings.GOOGLE_REVIEW_OTP
        )
    ):
        customer = (
            Customer.objects
            .filter(phone=phone)
            .first()
        )

        if not customer:
            logger.error(
                "Google Play reviewer account does not exist: %s",
                phone
            )

            return JsonResponse(
                {
                    "success": False,
                    "message": (
                        "Review account is not configured correctly."
                    )
                },
                status=500
            )

        if not customer.is_active:
            return JsonResponse(
                {
                    "success": False,
                    "message": (
                        "Your LOKA account is currently inactive."
                    )
                },
                status=403
            )

        customer.is_verified = True
        customer.last_login_at = timezone.now()

        customer.save(
            update_fields=[
                "is_verified",
                "last_login_at"
            ]
        )

        # Create customer session
        request.session["customer_id"] = customer.id
        request.session["customer_phone"] = customer.phone

        # Remove temporary login phone
        request.session.pop(
            "pending_login_phone",
            None
        )

        request.session.modified = True

        return JsonResponse(
            {
                "success": True,
                "existing_customer": True,
                "needs_registration": False,
                "message": "Login successful.",
                "redirect_url": "/"
            }
        )

    # --------------------------------------------------------
    # Get latest OTP
    # --------------------------------------------------------

    otp_record = (
        CustomerOTP.objects
        .filter(
            phone=phone,
            purpose="LOGIN",
            is_used=False
        )
        .order_by("-created_at")
        .first()
    )

    if not otp_record:
        return JsonResponse(
            {
                "success": False,
                "message": "OTP not found. Please request a new OTP."
            },
            status=400
        )

    # --------------------------------------------------------
    # Check expiry
    # --------------------------------------------------------

    if otp_record.is_expired():
        return JsonResponse(
            {
                "success": False,
                "message": "OTP has expired. Please request a new OTP."
            },
            status=400
        )

    # --------------------------------------------------------
    # Maximum 3 attempts
    # --------------------------------------------------------

    if otp_record.attempts >= 3:
        return JsonResponse(
            {
                "success": False,
                "message": "Too many attempts. Please request a new OTP."
            },
            status=400
        )

    # --------------------------------------------------------
    # Check OTP
    # --------------------------------------------------------

    if not check_password(
        entered_otp,
        otp_record.otp
    ):

        otp_record.attempts += 1
        otp_record.save(
            update_fields=["attempts"]
        )

        attempts_left = 3 - otp_record.attempts

        return JsonResponse(
            {
                "success": False,
                "message": (
                    f"Invalid OTP. "
                    f"{attempts_left} attempt(s) remaining."
                )
            },
            status=400
        )

    # ========================================================
    # OTP CORRECT
    # ========================================================

    otp_record.is_used = True
    otp_record.verified_at = timezone.now()
    otp_record.save(
        update_fields=[
            "is_used",
            "verified_at"
        ]
    )

    # --------------------------------------------------------
    # Find existing customer
    # --------------------------------------------------------

    customer = (
        Customer.objects
        .filter(phone=phone)
        .first()
    )

    # --------------------------------------------------------
    # Existing customer
    # --------------------------------------------------------

    if customer:

        if not customer.is_active:
            return JsonResponse(
                {
                    "success": False,
                    "message": (
                        "Your LOKA account is currently inactive."
                    )
                },
                status=403
            )

        customer.is_verified = True
        customer.last_login_at = timezone.now()

        customer.save(
            update_fields=[
                "is_verified",
                "last_login_at"
            ]
        )

        # Create customer session
        request.session["customer_id"] = customer.id
        request.session["customer_phone"] = customer.phone

        # Remove temporary login phone
        request.session.pop(
            "pending_login_phone",
            None
        )

        request.session.modified = True

        return JsonResponse(
            {
                "success": True,
                "existing_customer": True,
                "needs_registration": False,
                "message": "Login successful.",
                "redirect_url": "/"
            }
        )

    # --------------------------------------------------------
    # New customer
    # --------------------------------------------------------

    request.session["verified_customer_phone"] = phone

    request.session.pop(
        "pending_login_phone",
        None
    )

    request.session.modified = True

    return JsonResponse(
        {
            "success": True,
            "existing_customer": False,
            "needs_registration": True,
            "message": "Mobile number verified.",
            "redirect_url": "/register/"
        }
    )


def customer_logout(request):
    """
    Log out the LOKA customer.
    """

    # Remove only customer authentication data.
    request.session.pop("customer_id", None)
    request.session.pop("customer_phone", None)
    request.session.pop("verified_customer_phone", None)
    request.session.pop("pending_login_phone", None)

    request.session.modified = True
    request.session.flush()
    return redirect("customer_login")

def customer_register(request):
    """
    Create a new LOKA customer after successful OTP verification.
    """

    verified_phone = request.session.get(
        "verified_customer_phone"
    )

    if not verified_phone:
        return redirect("customer_login")

    # Already logged in
    customer = get_logged_in_customer(request)

    if customer:
        return redirect("home")

    # --------------------------------------------------------
    # GET
    # --------------------------------------------------------

    if request.method == "GET":
        return render(
            request,
            "customer_register.html",
            {
                "phone": verified_phone
            }
        )

    # --------------------------------------------------------
    # POST
    # --------------------------------------------------------

    name = (
        request.POST.get("name") or ""
    ).strip()

    email = (
        request.POST.get("email") or ""
    ).strip()

    referral_code = (
        request.POST.get("referral_code") or ""
    ).strip().upper()

    if not name:
        return render(
            request,
            "customer_register.html",
            {
                "phone": verified_phone,
                "error": "Please enter your name."
            }
        )

    if len(name) > 150:
        return render(
            request,
            "customer_register.html",
            {
                "phone": verified_phone,
                "error": "Name is too long."
            }
        )

    # --------------------------------------------------------
    # Validate referral code
    # --------------------------------------------------------

    referrer = None

    if referral_code:
        referrer = Customer.objects.filter(
            referral_code=referral_code
        ).first()

        if not referrer:
            return render(
                request,
                "customer_register.html",
                {
                    "phone": verified_phone,
                    "error": "Invalid referral code."
                }
            )

        # Prevent self-referral
        if referrer.phone == verified_phone:
            return render(
                request,
                "customer_register.html",
                {
                    "phone": verified_phone,
                    "error": "You cannot use your own referral code."
                }
            )

    # --------------------------------------------------------
    # Create / retrieve customer safely
    # --------------------------------------------------------

    try:
        with transaction.atomic():

            customer, created = Customer.objects.get_or_create(
                phone=verified_phone,
                defaults={
                    "name": name,
                    "email": email,
                    "is_active": True,
                    "is_verified": True,
                    "last_login_at": timezone.now(),
                    "referral_code": generate_referral_code(name),
                }
            )

            if created and referrer:
                CustomerReferral.objects.create(
                    referrer=referrer,
                    referred_customer=customer,
                    referral_code=referral_code
                )

    except IntegrityError:

        customer = Customer.objects.filter(
            phone=verified_phone
        ).first()

        if not customer:
            return render(
                request,
                "customer_register.html",
                {
                    "phone": verified_phone,
                    "error": (
                        "Unable to create your account. "
                        "Please try again."
                    )
                }
            )

    # --------------------------------------------------------
    # Login customer immediately
    # --------------------------------------------------------

    request.session["customer_id"] = customer.id
    request.session["customer_phone"] = customer.phone

    request.session.pop(
        "verified_customer_phone",
        None
    )

    request.session.modified = True

    return redirect("customer_registration_success")

def customer_otp_page(request):
    """
    Display OTP verification page for the
    phone number stored in the login session.
    """

    phone = request.session.get(
        "pending_login_phone"
    )

    if not phone:
        return redirect("customer_login")

    phone = normalize_customer_phone(phone)

    return render(
        request,
        "customer_otp.html",
        {
            "phone": phone
        }
    )

def resend_login_otp(request):
    """
    Resend LOKA customer login OTP.
    """

    if request.method != "POST":
        return JsonResponse(
            {
                "success": False,
                "message": "Invalid request."
            },
            status=405
        )

    # --------------------------------------------------------
    # Get phone from session
    # --------------------------------------------------------

    phone = request.session.get(
        "pending_login_phone"
    )

    if not phone:
        return JsonResponse(
            {
                "success": False,
                "message": (
                    "Your login session has expired. "
                    "Please start again."
                )
            },
            status=400
        )

    phone = normalize_customer_phone(phone)

    if len(phone) != 10:
        return JsonResponse(
            {
                "success": False,
                "message": "Invalid mobile number."
            },
            status=400
        )

    # ============================================================
    # GOOGLE PLAY REVIEWER LOGIN
    # ============================================================

    if (
        settings.GOOGLE_REVIEW_PHONE
        and phone == settings.GOOGLE_REVIEW_PHONE
    ):
        return JsonResponse(
            {
                "success": True,
                "message": (
                    "Your review OTP is reusable. "
                    "Please enter the OTP provided in the "
                    "Google Play review instructions."
                ),
                "review_account": True
            }
        )

    # --------------------------------------------------------
    # Get latest OTP
    # --------------------------------------------------------

    latest_otp = (
        CustomerOTP.objects
        .filter(
            phone=phone,
            purpose="LOGIN"
        )
        .order_by("-created_at")
        .first()
    )


    # --------------------------------------------------------
    # 6-HOUR OTP LIMIT
    # --------------------------------------------------------

    if latest_otp and latest_otp.resend_count >= LOGIN_OTP_MAX_SENDS - 1:

        block_until = (
            latest_otp.created_at
            + timedelta(hours=LOGIN_OTP_BLOCK_HOURS)
        )

        now = timezone.now()

        if now < block_until:

            remaining_seconds = int(
                (block_until - now).total_seconds()
            )

            remaining_hours = remaining_seconds // 3600
            remaining_minutes = (
                remaining_seconds % 3600
            ) // 60

            if remaining_hours > 0:
                wait_message = (
                    f"{remaining_hours} hour(s) "
                    f"{remaining_minutes} minute(s)"
                )
            else:
                wait_message = (
                    f"{remaining_minutes} minute(s)"
                )

            return JsonResponse(
                {
                    "success": False,
                    "message": (
                        "Maximum OTP limit reached. "
                        f"Please try again after {wait_message}."
                    ),
                    "otp_blocked": True,
                    "retry_after": remaining_seconds
                },
                status=429
            )

        # ---------------------------------------------
        # 6 HOURS PASSED → RESET COUNTER
        # ---------------------------------------------

        latest_otp = None

    # --------------------------------------------------------
    # 30-second cooldown
    # --------------------------------------------------------

    if latest_otp:

        seconds_since_creation = (
            timezone.now() -
            latest_otp.created_at
        ).total_seconds()

        if seconds_since_creation < 30:

            remaining = max(
                1,
                int(30 - seconds_since_creation)
            )

            return JsonResponse(
                {
                    "success": False,
                    "message": (
                        f"Please wait {remaining} "
                        f"seconds before requesting "
                        f"another OTP."
                    )
                },
                status=429
            )

    # --------------------------------------------------------
    # Generate new OTP
    # --------------------------------------------------------

    otp = str(
        random.randint(100000, 999999)
    )

    expires_at = (
        timezone.now() +
        timedelta(minutes=5)
    )

    previous_resend_count = 0

    if latest_otp:
        previous_resend_count = (
            latest_otp.resend_count
        )

    new_otp = CustomerOTP.objects.create(
        phone=phone,
        otp=make_password(otp),
        purpose="LOGIN",
        expires_at=expires_at,
        resend_count=previous_resend_count + 1
    )

    # --------------------------------------------------------
    # Send new OTP FIRST
    # --------------------------------------------------------

    whatsapp_response = send_whatsapp_login_otp(
        phone,
        otp
    )

    # --------------------------------------------------------
    # WhatsApp failed
    # --------------------------------------------------------

    if whatsapp_response is None:

        logger.error(
            "WhatsApp resend OTP failed for %s",
            phone
        )

        new_otp.delete()

        return JsonResponse(
            {
                "success": False,
                "message": (
                    "Unable to resend OTP right now. "
                    "Please try again."
                )
            },
            status=500
        )

    if not whatsapp_response.ok:

        logger.error(
            "WhatsApp resend OTP failed | "
            "Status=%s | Response=%s",
            whatsapp_response.status_code,
            whatsapp_response.text
        )

        new_otp.delete()

        return JsonResponse(
            {
                "success": False,
                "message": (
                    "Unable to resend OTP right now. "
                    "Please try again."
                )
            },
            status=502
        )

    # --------------------------------------------------------
    # WhatsApp SUCCESS
    # Now invalidate previous OTPs
    # --------------------------------------------------------

    CustomerOTP.objects.filter(
        phone=phone,
        purpose="LOGIN",
        is_used=False
    ).exclude(
        id=new_otp.id
    ).update(
        is_used=True
    )

    # --------------------------------------------------------
    # SUCCESS
    # --------------------------------------------------------

    return JsonResponse(
        {
            "success": True,
            "message": "OTP resent successfully."
        }
    )


def customer_profile(request):
    """
    Display the logged-in LOKA customer's profile page.
    """

    customer = get_logged_in_customer(request)

    if not customer:
        return redirect("customer_login")

    return render(
        request,
        "customer_profile.html",
        {
            "customer": customer,
            "show_navbar": False,
            "simple_navbar": True,
            "show_floating_cart": False,
        }
    )

def my_journey(request):
    """
    Display the logged-in customer's My Journey rewards
    and progress toward the first 10 delivered orders.
    """

    customer = get_logged_in_customer(request)

    if not customer:
        return redirect("customer_login")

    # Count only successfully delivered orders.
    delivered_count = Order.objects.filter(
        phone=customer.phone,
        status="DELIVERED",
        created_at__date__gte=JOURNEY_START_DATE
    ).count()

    # Reward milestones for the first 10 delivered orders.
    milestones = [
        {
            "number": 1,
            "title": "Welcome Reward",
            "description": "Earn ₹20 LOKA Money",
            "reward_type": "LOKA_MONEY",
            "amount": Decimal("20.00"),
            "icon": "💰",
        },
        {
            "number": 3,
            "title": "Coupon Reward",
            "description": "Get a ₹20 coupon",
            "reward_type": "COUPON",
            "amount": Decimal("20.00"),
            "icon": "🎟️",
        },
        {
            "number": 5,
            "title": "Free Delivery",
            "description": "Enjoy free delivery",
            "reward_type": "FREE_DELIVERY",
            "amount": Decimal("0.00"),
            "icon": "🛵",
        },
        {
            "number": 7,
            "title": "Bonus Reward",
            "description": "Earn ₹30 LOKA Money",
            "reward_type": "LOKA_MONEY",
            "amount": Decimal("30.00"),
            "icon": "🎁",
        },
        {
            "number": 10,
            "title": "Free Delivery",
            "description": "Enjoy free delivery",
            "reward_type": "FREE_DELIVERY",
            "amount": Decimal("0.00"),
            "icon": "🏆",
        },
    ]

    # Fetch the rewards already recorded for this customer.
    rewards = CustomerJourneyReward.objects.filter(
        customer=customer,
        journey_start_date=JOURNEY_START_DATE
    ).select_related("coupon", "source_order")

    rewards_by_milestone = {
        reward.milestone_number: reward
        for reward in rewards
    }

    # Attach reward information and progress status.
    for milestone in milestones:
        reward = rewards_by_milestone.get(
            milestone["number"]
        )

        milestone["reward"] = reward
        milestone["earned"] = reward is not None

        if reward:
            milestone["status_label"] = (
                "Completed"
                if reward.status == CustomerJourneyReward.USED
                else "Reward Unlocked"
            )
        elif delivered_count >= milestone["number"]:
            # The order count reached the milestone, but no reward
            # record exists. This should not normally happen.
            milestone["status_label"] = "Processing"
        else:
            milestone["status_label"] = "Locked"

    # Find the next reward milestone.
    next_milestone = next(
        (
            milestone
            for milestone in milestones
            if milestone["number"] > delivered_count
        ),
        None
    )

    # Progress toward completing 10 delivered orders.
    journey_progress = min(
        delivered_count * 10,
        100
    )

    orders_to_next_milestone = (
        next_milestone["number"] - delivered_count
        if next_milestone
        else 0
    )

    return render(
        request,
        "my_journey.html",
        {
            "customer": customer,
            "delivered_count": delivered_count,
            "milestones": milestones,
            "next_milestone": next_milestone,
            "journey_progress": journey_progress,
            "orders_to_next_milestone": orders_to_next_milestone,
            "journey_complete": delivered_count >= 10,
            "show_navbar": False,
            "simple_navbar": True,
            "show_floating_cart": False,
        }
    )

def referral_program(request):
    """
    Display the logged-in customer's Referral Program page.
    """

    customer = get_logged_in_customer(request)

    if not customer:
        return redirect("customer_login")

    account = LokaMoneyAccount.objects.filter(
        customer=customer
    ).first()

    loka_money_balance = account.balance if account else Decimal("0.00")

    referrals = CustomerReferral.objects.filter(
        referrer=customer
    ).select_related("referred_customer")

    total_referrals = referrals.count()

    successful_referrals = referrals.filter(
        is_rewarded=True
    ).count()

    total_referral_earnings = referrals.filter(
        is_rewarded=True
    ).aggregate(
        total=Sum("reward_amount")
    )["total"] or Decimal("0.00")

    return render(
        request,
        "referral_program.html",
        {
            "customer": customer,
            "loka_money_balance": loka_money_balance,
            "referrals": referrals,
            "total_referrals": total_referrals,
            "successful_referrals": successful_referrals,
            "total_referral_earnings": total_referral_earnings,
            "show_navbar": False,
            "simple_navbar": True,
            "show_floating_cart": False,
        }
    )


def my_info(request):
    """
    Display and update the logged-in LOKA customer's information.
    """

    customer = get_logged_in_customer(request)

    # ---------------------------------------------------------
    # SECURITY: Customer must be logged in
    # ---------------------------------------------------------
    if not customer:
        return redirect("customer_login")

    # ---------------------------------------------------------
    # UPDATE PROFILE
    # ---------------------------------------------------------
    if request.method == "POST":

        name = (request.POST.get("name") or "").strip()
        email = (request.POST.get("email") or "").strip()
        gender = (request.POST.get("gender") or "").strip()
        date_of_birth = (request.POST.get("date_of_birth") or "").strip()

        # -----------------------------------------------------
        # NAME VALIDATION
        # -----------------------------------------------------
        if not name:

            messages.error(
                request,
                "Please enter your name."
            )

            return render(
                request,
                "my_info.html",
                {
                    "customer": customer,
                    "simple_navbar": True,
                    "show_navbar": False,
                    "show_floating_cart": False,
                }
            )

        if len(name) > 150:

            messages.error(
                request,
                "Name is too long."
            )

            return render(
                request,
                "my_info.html",
                {
                    "customer": customer,
                    "simple_navbar": True,
                    "show_navbar": False,
                    "show_floating_cart": False,
                }
            )

        # -----------------------------------------------------
        # EMAIL VALIDATION
        # -----------------------------------------------------
        if email:

            from django.core.validators import validate_email
            from django.core.exceptions import ValidationError

            try:

                validate_email(email)

            except ValidationError:

                messages.error(
                    request,
                    "Please enter a valid email address."
                )

                return render(
                    request,
                    "my_info.html",
                    {
                        "customer": customer,
                        "simple_navbar": True,
                        "show_navbar": False,
                        "show_floating_cart": False,
                    }
                )

        # -----------------------------------------------------
        # GENDER VALIDATION
        # -----------------------------------------------------
        valid_genders = {
            choice[0]
            for choice in Customer.GENDER_CHOICES
        }

        if gender and gender not in valid_genders:

            messages.error(
                request,
                "Invalid gender selection."
            )

            return render(
                request,
                "my_info.html",
                {
                    "customer": customer,
                    "simple_navbar": True,
                    "show_navbar": False,
                    "show_floating_cart": False,
                }
            )

        # -----------------------------------------------------
        # DATE OF BIRTH VALIDATION
        # -----------------------------------------------------
        parsed_dob = None

        if date_of_birth:

            try:

                parsed_dob = datetime.strptime(
                    date_of_birth,
                    "%Y-%m-%d"
                ).date()

            except ValueError:

                messages.error(
                    request,
                    "Please enter a valid date of birth."
                )

                return render(
                    request,
                    "my_info.html",
                    {
                        "customer": customer,
                        "simple_navbar": True,
                        "show_navbar": False,
                        "show_floating_cart": False,
                    }
                )

        # -----------------------------------------------------
        # UPDATE CUSTOMER
        # -----------------------------------------------------

        customer.name = name
        customer.email = email
        customer.gender = gender or None
        customer.date_of_birth = parsed_dob

        customer.save()

        # Keep session phone synchronized
        request.session["customer_phone"] = customer.phone
        request.session.modified = True

        messages.success(
            request,
            "Your profile has been updated successfully."
        )

        return redirect("my_info")

    # ---------------------------------------------------------
    # DISPLAY PROFILE
    # ---------------------------------------------------------

    return render(
        request,
        "my_info.html",
        {
            "customer": customer,
            "simple_navbar": True,
            "show_navbar": False,
            "show_floating_cart": False,
        }
    )

from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_exempt

from .models import DeviceToken

@csrf_exempt
@require_POST
def link_logged_in_fcm_token(request):

    customer = get_logged_in_customer(request)

    if not customer:
        print("❌ FCM LINK: CUSTOMER NOT LOGGED IN")
        print("SESSION:", dict(request.session))

        return JsonResponse(
            {
                "success": False,
                "message": "Customer is not logged in."
            },
            status=401
        )

    try:
        import json

        data = json.loads(
            request.body.decode("utf-8")
        )

        token = str(
            data.get("token", "")
        ).strip()

    except Exception as e:

        print("❌ FCM LINK JSON ERROR:", e)

        return JsonResponse(
            {
                "success": False,
                "message": "Invalid request."
            },
            status=400
        )

    if not token:

        return JsonResponse(
            {
                "success": False,
                "message": "FCM token missing."
            },
            status=400
        )

    device = DeviceToken.objects.filter(
        token=token
    ).first()

    if device:

        device.phone = customer.phone

        device.save(
            update_fields=["phone"]
        )

        print(
            "✅ FCM TOKEN LINKED:",
            "TOKEN =", token,
            "PHONE =", customer.phone
        )

        return JsonResponse({
            "success": True,
            "created": False
        })

    device = DeviceToken.objects.create(
        token=token,
        phone=customer.phone
    )

    print(
        "✅ FCM TOKEN CREATED + LINKED:",
        "TOKEN =", token,
        "PHONE =", customer.phone
    )

    return JsonResponse({
        "success": True,
        "created": True
    })

def customer_registration_success(request):

    customer = get_logged_in_customer(request)

    if not customer:
        return redirect("customer_login")

    return render(
        request,
        "customer_registration_success.html"
    )


def order_again(request, favorite_id):
    """
    Rebuild the cart from a customer's favorite order
    and redirect to checkout.

    Only the logged-in customer's own favorite order
    can be used.
    """

    customer = get_logged_in_customer(request)

    if not customer:
        return redirect("customer_login")

    # ---------------------------------
    # GET CUSTOMER'S FAVORITE ORDER
    # ---------------------------------

    favorite = get_object_or_404(
        FavoriteOrder.objects.select_related(
            "order__store"
        ),
        id=favorite_id,
        customer=customer
    )

    order = favorite.order
    store = order.store

    # ---------------------------------
    # CHECK STORE
    # ---------------------------------

    if not is_store_open_cached(store):

        request.session["order_again_store_closed"] = {
            "store_name": store.name,
            "message": (
                f"{store.name} is currently closed. "
                "Please try again when the store is open."
            )
        }
        request.session.modified = True

        return redirect(f"{reverse('my_orders')}#favourite")

    # ---------------------------------
    # GET ORIGINAL ORDER ITEMS
    # ---------------------------------

    order_items = (
        OrderItem.objects
        .filter(order=order)
        .select_related("product", "bundle")
    )

    if not order_items.exists():

        messages.error(
            request,
            "This order has no items available to order again."
        )

        return redirect(
            f"{reverse('my_orders')}#favourite"
        )

    # ---------------------------------
    # BUILD NEW CART
    # ---------------------------------

    cart_items = {}

    unavailable_items = []

    for item in order_items:

        # -----------------------------
        # PRODUCT
        # -----------------------------

        if item.product:

            product = item.product

            # Product no longer active
            if not product.is_active:

                unavailable_items.append(
                    product.name
                )
                continue

            # Product no longer available
            if not product.is_available_now():

                unavailable_items.append(
                    product.name
                )
                continue

            cart_items[str(product.id)] = {
                "quantity": item.quantity
            }

        # -----------------------------
        # BUNDLE
        # -----------------------------

        elif item.bundle:

            bundle = item.bundle

            # -----------------------------
            # BUNDLE ACTIVE CHECK
            # -----------------------------

            if not bundle.is_active:

                unavailable_items.append(
                    item.bundle_name or bundle.name or "Bundle"
                )

                continue

            # -----------------------------
            # CHECK PRODUCTS INSIDE BUNDLE
            # -----------------------------

            bundle_items = (
                BundleItem.objects
                .filter(bundle=bundle)
                .select_related("product")
            )

            bundle_unavailable = []

            for bundle_item in bundle_items:

                product = bundle_item.product

                if not product:
                    bundle_unavailable.append(
                        "Missing product"
                    )
                    continue

                if not product.is_active:
                    bundle_unavailable.append(
                        product.name
                    )
                    continue

                if not product.is_available_now():
                    bundle_unavailable.append(
                        product.name
                    )
                    continue

            # -----------------------------
            # BUNDLE NOT AVAILABLE
            # -----------------------------

            if bundle_unavailable:

                unavailable_items.append(
                    f"{item.bundle_name or bundle.name}: "
                    + ", ".join(bundle_unavailable)
                )

                continue

            # -----------------------------
            # BUNDLE AVAILABLE
            # -----------------------------

            cart_items[f"bundle_{bundle.id}"] = {
                "quantity": item.quantity
            }

    # ---------------------------------
    # ITEMS NOT AVAILABLE
    # ---------------------------------

    if unavailable_items:

        request.session["order_again_unavailable"] = (
            unavailable_items
        )

        request.session.modified = True

        messages.warning(
            request,
            "Some items from this order are currently unavailable."
        )

        return redirect(
            f"{reverse('my_orders')}#favourite"
        )

    # ---------------------------------
    # NOTHING LEFT
    # ---------------------------------

    if not cart_items:

        messages.error(
            request,
            "None of the items from this order are currently available."
        )

        return redirect(
            f"{reverse('my_orders')}#favourite"
        )

    # ---------------------------------
    # CREATE SESSION CART
    # ---------------------------------

    request.session["cart"] = {
        "store_id": store.id,
        "items": cart_items
    }

    request.session.modified = True

    # ---------------------------------
    # GO TO EXISTING CHECKOUT
    # ---------------------------------

    return redirect("checkout")


def generate_referral_code(name):
    """
    Generate a unique LOKA referral code using
    the first 3 characters of the customer's name
    followed by a random unique code.
    """

    prefix = "".join(
        char for char in (name or "").upper()
        if char.isalnum()
    )[:3]

    # Fallback if name has fewer than 3 usable characters
    prefix = prefix.ljust(3, "X")

    while True:
        suffix = "".join(
            random.choices(
                string.ascii_uppercase + string.digits,
                k=6
            )
        )

        code = f"{prefix}{suffix}"

        if not Customer.objects.filter(
            referral_code=code
        ).exists():
            return code

from decimal import Decimal, InvalidOperation

@login_required
def admin_credit_loka_money(request):
    """
    Staff-only endpoint to manually credit LOKA Money
    to a customer's account.
    """

    if not request.user.is_staff:
        return JsonResponse(
            {
                "success": False,
                "message": "Permission denied."
            },
            status=403
        )

    if request.method != "POST":
        return JsonResponse(
            {
                "success": False,
                "message": "Invalid request."
            },
            status=405
        )

    phone = (
        request.POST.get("phone") or ""
    ).strip()

    amount = (
        request.POST.get("amount") or ""
    ).strip()

    description = (
        request.POST.get("description") or ""
    ).strip()

    if not phone:
        return JsonResponse(
            {
                "success": False,
                "message": "Customer phone number is required."
            },
            status=400
        )

    if not amount:
        return JsonResponse(
            {
                "success": False,
                "message": "Amount is required."
            },
            status=400
        )

    if not description:
        return JsonResponse(
            {
                "success": False,
                "message": "Description is required."
            },
            status=400
        )

    try:
        amount = Decimal(amount)
    except (InvalidOperation, ValueError):
        return JsonResponse(
            {
                "success": False,
                "message": "Invalid amount."
            },
            status=400
        )

    if amount <= 0:
        return JsonResponse(
            {
                "success": False,
                "message": "Amount must be greater than zero."
            },
            status=400
        )

    if amount > Decimal("10000.00"):
        return JsonResponse(
            {
                "success": False,
                "message": "Maximum manual credit is ₹10,000 per transaction."
            },
            status=400
        )

    customer = Customer.objects.filter(
        phone=phone
    ).first()

    if not customer:
        return JsonResponse(
            {
                "success": False,
                "message": "Customer not found."
            },
            status=404
        )

    try:
        transaction_record = credit_loka_money(
            customer=customer,
            amount=amount,
            description=description
        )

        return JsonResponse(
            {
                "success": True,
                "message": "LOKA Money credited successfully.",
                "balance": str(
                    transaction_record.balance_after
                )
            }
        )

    except Exception:
        return JsonResponse(
            {
                "success": False,
                "message": "Unable to credit LOKA Money. Please try again."
            },
            status=500
        )

@login_required
def admin_debit_loka_money(request):
    """
    Manually debit LOKA Money from a customer.
    """

    if not request.user.is_staff:
        return JsonResponse(
            {
                "success": False,
                "message": "Permission denied."
            },
            status=403
        )

    if request.method != "POST":
        return JsonResponse(
            {
                "success": False,
                "message": "Invalid request."
            },
            status=405
        )

    phone = (request.POST.get("phone") or "").strip()
    amount = (request.POST.get("amount") or "").strip()
    description = (request.POST.get("description") or "").strip()

    # -----------------------------------
    # VALIDATE CUSTOMER
    # -----------------------------------

    if not phone:
        return JsonResponse(
            {
                "success": False,
                "message": "Customer phone number is required."
            },
            status=400
        )

    customer = Customer.objects.filter(
        phone=phone,
        is_active=True
    ).first()

    if not customer:
        return JsonResponse(
            {
                "success": False,
                "message": "Customer not found."
            },
            status=404
        )

    # -----------------------------------
    # VALIDATE AMOUNT
    # -----------------------------------

    try:
        amount = Decimal(amount)
    except Exception:
        return JsonResponse(
            {
                "success": False,
                "message": "Invalid debit amount."
            },
            status=400
        )

    if amount <= Decimal("0.00"):
        return JsonResponse(
            {
                "success": False,
                "message": "Debit amount must be greater than zero."
            },
            status=400
        )

    # -----------------------------------
    # MAXIMUM MANUAL DEBIT
    # -----------------------------------

    if amount > Decimal("10000.00"):
        return JsonResponse(
            {
                "success": False,
                "message": (
                    "Maximum manual debit is ₹10,000 "
                    "per transaction."
                )
            },
            status=400
        )

    # -----------------------------------
    # VALIDATE DESCRIPTION
    # -----------------------------------

    if not description:
        return JsonResponse(
            {
                "success": False,
                "message": "Description is required."
            },
            status=400
        )

    description = description[:255]

    # -----------------------------------
    # GET WALLET
    # -----------------------------------

    account = (
        LokaMoneyAccount.objects
        .filter(customer=customer)
        .first()
    )

    if not account:
        return JsonResponse(
            {
                "success": False,
                "message": "Customer has no LOKA Money balance."
            },
            status=400
        )

    # -----------------------------------
    # LOCK + DEBIT WALLET
    # -----------------------------------

    try:

        with transaction.atomic():

            account = (
                LokaMoneyAccount.objects
                .select_for_update()
                .get(id=account.id)
            )

            if account.balance < amount:
                return JsonResponse(
                    {
                        "success": False,
                        "message": (
                            f"Insufficient LOKA Money balance. "
                            f"Available balance: "
                            f"₹{account.balance:.2f}"
                        )
                    },
                    status=400
                )

            account.balance -= amount

            account.save(
                update_fields=[
                    "balance",
                    "updated_at"
                ]
            )

            transaction_record = (
                LokaMoneyTransaction.objects.create(
                    account=account,
                    transaction_type=(
                        LokaMoneyTransaction.DEBIT
                    ),
                    amount=amount,
                    balance_after=account.balance,
                    description=description
                )
            )

    except Exception as e:

        logger.error(
            f"Manual LOKA Money debit failed: {e}",
            exc_info=True
        )

        return JsonResponse(
            {
                "success": False,
                "message": "Unable to debit LOKA Money."
            },
            status=500
        )

    return JsonResponse(
        {
            "success": True,
            "message": "LOKA Money debited successfully.",
            "balance": str(
                transaction_record.balance_after
            )
        }
    )

@login_required
def admin_loka_money(request):
    """
    Display the LOKA Money admin page.
    """

    if not request.user.is_staff:
        return JsonResponse(
            {
                "success": False,
                "message": "Permission denied."
            },
            status=403
        )

    customers = (
        Customer.objects
        .select_related("loka_money_account")
        .all()
        .order_by("name")
    )

    total_customers = customers.count()

    customers_with_balance = customers.filter(
        loka_money_account__balance__gt=0
    ).count()

    total_loka_money = (
        LokaMoneyAccount.objects
        .aggregate(
            total=Sum("balance")
        )["total"]
        or Decimal("0.00")
    )

    return render(
        request,
        "admin_loka_money.html",
        {
            "customers": customers,
            "total_customers": total_customers,
            "customers_with_balance": customers_with_balance,
            "total_loka_money": total_loka_money,
        }
    )

@login_required
def admin_loka_money_transactions(request):
    """
    Return LOKA Money transaction history for a customer.
    """

    if not request.user.is_staff:
        return JsonResponse(
            {
                "success": False,
                "message": "Permission denied."
            },
            status=403
        )

    phone = (request.GET.get("phone") or "").strip()

    if not phone:
        return JsonResponse(
            {
                "success": False,
                "message": "Customer phone number is required."
            },
            status=400
        )

    customer = (
        Customer.objects
        .filter(
            phone=phone,
            is_active=True
        )
        .first()
    )

    if not customer:
        return JsonResponse(
            {
                "success": False,
                "message": "Customer not found."
            },
            status=404
        )

    account = (
        LokaMoneyAccount.objects
        .filter(customer=customer)
        .first()
    )

    if not account:
        return JsonResponse({
            "success": True,
            "customer": {
                "name": customer.name,
                "phone": customer.phone
            },
            "balance": "0.00",
            "transactions": []
        })

    transactions = (
        LokaMoneyTransaction.objects
        .filter(account=account)
        .select_related("order")
        .order_by("-created_at")
    )

    transaction_data = []

    for item in transactions:

        transaction_data.append({
            "id": item.id,
            "type": item.transaction_type,
            "amount": str(item.amount),
            "balance_after": str(item.balance_after),
            "description": item.description,
            "created_at": item.created_at.strftime(
                "%d %b %Y, %I:%M %p"
            ),
            "order_id": item.order_id
        })

    return JsonResponse({
        "success": True,
        "customer": {
            "name": customer.name,
            "phone": customer.phone
        },
        "balance": str(account.balance),
        "transactions": transaction_data
    })


# ============================================================
# LOKA STORE PARTNER
# ============================================================

def partner_login(request):
    """
    Login page for LOKA restaurant/store partners.
    """

    # Already logged in as a valid partner
    if request.user.is_authenticated:
        profile = getattr(
            request.user,
            "store_partner_profile",
            None
        )

        if profile and profile.is_active:
            return redirect("partner_dashboard")

    if request.method == "POST":

        username = request.POST.get(
            "username",
            ""
        ).strip()

        password = request.POST.get(
            "password",
            ""
        )

        user = authenticate(
            request,
            username=username,
            password=password
        )

        if user is None:
            return render(
                request,
                "partner_login.html",
                {
                    "error": "Invalid username or password."
                }
            )

        profile = getattr(
            user,
            "store_partner_profile",
            None
        )

        if not profile:
            return render(
                request,
                "partner_login.html",
                {
                    "error": "This account is not registered as a store partner."
                }
            )

        if not profile.is_active:
            return render(
                request,
                "partner_login.html",
                {
                    "error": "Your partner account is inactive."
                }
            )

        login(request, user)

        return redirect("partner_dashboard")

    return render(
        request,
        "partner_login.html"
    )


@login_required
def partner_dashboard(request):
    """
    Main dashboard for the logged-in store partner.

    The store is always taken from StorePartnerProfile.
    The partner cannot select another store.
    """

    profile = getattr(
        request.user,
        "store_partner_profile",
        None
    )

    # User is logged in but isn't a store partner
    if not profile:
        logout(request)
        return redirect("partner_login")

    # Partner account disabled
    if not profile.is_active:
        logout(request)
        return redirect("partner_login")

    store = profile.store

    products = (
        Product.objects
        .filter(store=store)
        .select_related("category")
        .order_by("category__name", "name")
    )

    # ========================================================
    # ORDER DATE FILTER
    # ========================================================

    today = timezone.localdate()

    selected_filter = request.GET.get(
        "order_filter",
        "today"
    )

    start_date = today
    end_date = today

    filter_label = "Today's Orders"

    # --------------------------------------------------------
    # TODAY
    # --------------------------------------------------------

    if selected_filter == "today":

        start_date = today
        end_date = today

        filter_label = "Today's Orders"

    # --------------------------------------------------------
    # THIS WEEK
    # Monday -> Sunday
    # --------------------------------------------------------

    elif selected_filter == "week":

        start_date = today - timedelta(
            days=today.weekday()
        )

        end_date = start_date + timedelta(days=6)

        filter_label = "This Week's Orders"

    # --------------------------------------------------------
    # THIS MONTH
    # --------------------------------------------------------

    elif selected_filter == "month":

        start_date = today.replace(day=1)

        if today.month == 12:

            next_month = today.replace(
                year=today.year + 1,
                month=1,
                day=1
            )

        else:

            next_month = today.replace(
                month=today.month + 1,
                day=1
            )

        end_date = next_month - timedelta(days=1)

        filter_label = "This Month's Orders"

    # --------------------------------------------------------
    # CUSTOM DATE RANGE
    # --------------------------------------------------------

    elif selected_filter == "custom":

        custom_start = request.GET.get(
            "start_date"
        )

        custom_end = request.GET.get(
            "end_date"
        )

        try:

            if custom_start:
                start_date = datetime.strptime(
                    custom_start,
                    "%Y-%m-%d"
                ).date()

            if custom_end:
                end_date = datetime.strptime(
                    custom_end,
                    "%Y-%m-%d"
                ).date()

            # If only one date is supplied
            if custom_start and not custom_end:
                end_date = start_date

            if custom_end and not custom_start:
                start_date = end_date

            # Prevent reversed range
            if start_date > end_date:

                start_date, end_date = (
                    end_date,
                    start_date
                )

            filter_label = (
                f"{start_date.strftime('%d %b %Y')}"
                f" - "
                f"{end_date.strftime('%d %b %Y')}"
            )

        except (ValueError, TypeError):

            # Invalid custom date → default to today
            selected_filter = "today"

            start_date = today
            end_date = today

            filter_label = "Today's Orders"

    # ========================================================
    # GET FILTERED ORDERS
    # ========================================================

    orders = (
        Order.objects
        .filter(
            store=store,
            created_at__date__gte=start_date,
            created_at__date__lte=end_date
        )
        .select_related("store")
        .prefetch_related(
            "items__product",
            "items__bundle"
        )
        .order_by("created_at", "id")
    )

    # ========================================================
    # FILTERED ORDER COUNTS
    # ========================================================

    total_orders = orders.count()

    new_orders = orders.filter(
        status="REQUEST_SUBMITTED"
    )

    accepted_orders = orders.filter(
        status="ACCEPTED"
    )

    failed_orders = orders.filter(
        status="FAILED"
    )

    # ========================================================
    # STORE DAILY ORDER NUMBER
    # ========================================================

    filtered_orders = list(orders)

    for order in filtered_orders:

        order.store_subtotal = Decimal("0.00")

        for item in order.items.all():

            store_price = (
                item.store_price
                if item.store_price is not None
                else item.price
            )

            order.store_subtotal += (
                Decimal(str(store_price)) * item.quantity
            )

    for order in filtered_orders:

        # Order number must remain based on
        # that particular calendar day.

        daily_order_count = Order.objects.filter(
            store=store,
            created_at__date=order.created_at.date(),
            created_at__lt=order.created_at
        ).count()

        order.store_day_order_number = (
            daily_order_count + 1
        )

    # ========================================================
    # DISPLAY ORDERS
    # ========================================================

    recent_orders = list(
        reversed(
            filtered_orders[-30:]
        )
    )

    # ========================================================
    # STORE OPEN/CLOSED STATUS
    # ========================================================

    try:

        store_is_open = store.is_open()

    except Exception:

        store_is_open = False

    # ========================================================
    # DASHBOARD CONTEXT
    # ========================================================

    context = {

        "profile": profile,

        "store": store,

        # Counts
        "total_orders": total_orders,

        "new_orders": new_orders,

        "accepted_orders": accepted_orders,

        "failed_orders": failed_orders,

        "products": products,

        # Orders
        "recent_orders": recent_orders,

        # Filter
        "selected_filter": selected_filter,

        "start_date": start_date,

        "end_date": end_date,

        "filter_label": filter_label,

        # Store status
        "store_is_open": store_is_open,

        # Existing layout settings
        "show_navbar": False,

        "show_floating_cart": False,

        "simple_navbar": False,
    }

    return render(
        request,
        "partner_dashboard.html",
        context
    )

@login_required
def partner_toggle_product_availability(request, product_id):
    profile = getattr(request.user, "store_partner_profile", None)

    if not profile or not profile.is_active:
        logout(request)
        return redirect("partner_login")

    store = profile.store

    if request.method != "POST":
        return redirect("partner_dashboard")

    product = get_object_or_404(
        Product,
        id=product_id,
        store=store
    )

    product.partner_unavailable = not product.partner_unavailable

    product.save(update_fields=["partner_unavailable"])

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({
            "success": True,
            "partner_unavailable": product.partner_unavailable,
        })

    return redirect("partner_dashboard")

# ============================================================
# PARTNER ORDER DETAIL
# ============================================================

@login_required
def partner_order_detail(request, order_id):

    # --------------------------------------------------------
    # GET LOGGED-IN PARTNER PROFILE
    # --------------------------------------------------------

    profile = (
        StorePartnerProfile.objects
        .select_related("store", "user")
        .filter(
            user=request.user,
            is_active=True
        )
        .first()
    )

    if not profile:
        logout(request)
        return redirect("partner_login")

    store = profile.store

    # --------------------------------------------------------
    # SECURITY CHECK
    # Order MUST belong to this partner's store.
    # --------------------------------------------------------

    order = get_object_or_404(
        Order.objects
        .select_related("store")
        .prefetch_related(
            "items__product",
            "items__bundle"
        ),
        id=order_id,
        store=store
    )

    # --------------------------------------------------------
    # PREPARE STORE PRICE DISPLAY
    # --------------------------------------------------------

    store_subtotal = Decimal("0.00")

    for item in order.items.all():

        store_price = (
            item.store_price
            if item.store_price is not None
            else item.price
        )

        item.display_price = Decimal(str(store_price))

        item.display_item_total = (
            item.display_price * item.quantity
        )

        store_subtotal += item.display_item_total

    order.store_subtotal = store_subtotal

    # Calculate the store's daily order number
    daily_order_count = Order.objects.filter(
        store=store,
        created_at__date=order.created_at.date(),
        created_at__lt=order.created_at
    ).count()

    order.store_day_order_number = daily_order_count + 1

    return render(
        request,
        "partner_order_detail.html",
        {
            "profile": profile,
            "store": store,
            "order": order,
            "show_navbar": False,
            "show_floating_cart": False,
            "simple_navbar": False,
        }
    )
# ============================================================
# PARTNER ACCEPT / REJECT ORDER
# ============================================================

@login_required
@require_POST
def partner_order_action(request, order_id):

    # --------------------------------------------------------
    # GET PARTNER PROFILE
    # --------------------------------------------------------

    profile = (
        StorePartnerProfile.objects
        .select_related("store", "user")
        .filter(
            user=request.user,
            is_active=True
        )
        .first()
    )

    if not profile:
        return JsonResponse(
            {
                "success": False,
                "message": "Partner account not found."
            },
            status=403
        )

    store = profile.store

    # --------------------------------------------------------
    # ACTION
    # --------------------------------------------------------

    action = request.POST.get(
        "action",
        ""
    ).strip().upper()

    if action not in [
        "ACCEPT",
        "REJECT",
        "IN_PROGRESS"
    ]:
        return JsonResponse(
            {
                "success": False,
                "message": "Invalid action."
            },
            status=400
        )

    # --------------------------------------------------------
    # LOCK ORDER
    # --------------------------------------------------------

    with transaction.atomic():

        order = (
            Order.objects
            .select_for_update()
            .filter(
                id=order_id,
                store=store
            )
            .first()
        )

        if not order:
            return JsonResponse(
                {
                    "success": False,
                    "message": "Order not found."
                },
                status=404
            )

                # ----------------------------------------------------
        # IN PROGRESS
        # ----------------------------------------------------

        if action == "IN_PROGRESS":

            # Order must already be accepted
            if order.status != "ACCEPTED":

                return JsonResponse(
                    {
                        "success": False,
                        "message": (
                            "Order must be accepted "
                            "before starting preparation."
                        ),
                        "status": order.status
                    },
                    status=409
                )

            order.status = "PICKED_UP"

            # Order.save() will automatically set picked_at
            # and run the existing customer notification logic.
            order.save()

            return redirect(
                "partner_order_detail",
                order_id=order.id
            )


        # ----------------------------------------------------
        # ACCEPT / REJECT MUST STILL BE PENDING
        # ----------------------------------------------------

        if order.status != "REQUEST_SUBMITTED":

            return JsonResponse(
                {
                    "success": False,
                    "message": (
                        "This order has already been "
                        "processed."
                    ),
                    "status": order.status
                },
                status=409
            )


        # ----------------------------------------------------
        # ACCEPT
        # ----------------------------------------------------

        if action == "ACCEPT":

            order.status = "ACCEPTED"

            # Use normal save() so your existing Order.save()
            # logic continues to run.
            order.save()

            # Tell Partner App to cancel remaining order alerts.
            transaction.on_commit(
                lambda: notify_partner_order_alert_cancelled(order)
            )

            return redirect(
                "partner_order_detail",
                order_id=order.id
            )


        # ----------------------------------------------------
        # REJECT
        # ----------------------------------------------------

        if action == "REJECT":
            from .models import RiderOrderOffer

            order.status = "FAILED"

            # Remove any assigned rider
            order.assigned_delivery = None
            order.delivery_partner_phone = ""

            order.save()

            # Get riders who received or accepted this order
            rider_ids = list(
                RiderOrderOffer.objects.filter(
                    order=order,
                    status__in=["PENDING", "ACCEPTED","PICKED_UP"]
                ).values_list("rider_id", flat=True).distinct()
            )

            # Cancel pending or accepted rider offers
            RiderOrderOffer.objects.filter(
                order=order,
                status__in=["PENDING", "ACCEPTED", "PICKED_UP"]
            ).update(
                status="CANCELLED",
                next_notification_at=None
            )

            # Notify affected riders after the transaction commits
            from .firebase import notify_rider_order_cancelled

            transaction.on_commit(
                lambda: notify_rider_order_cancelled(order, rider_ids)
            )

            transaction.on_commit(
                lambda: notify_partner_order_alert_cancelled(order)
            )

        
            return redirect(
                "partner_order_detail",
                order_id=order.id
            )


@login_required
def partner_logout(request):
    """
    Logout store partner.
    """

    profile = getattr(
        request.user,
        "store_partner_profile",
        None
    )

    logout(request)

    return redirect("partner_login")

# ============================================================
# PARTNER FCM TOKEN
# ============================================================

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def save_partner_fcm_token(request):

    token = (
        request.data
        .get("token", "")
        .strip()
    )

    if not token:

        return Response(
            {
                "success": False,
                "message": "FCM token required."
            },
            status=400
        )

    profile = (
        StorePartnerProfile.objects
        .select_related("store")
        .filter(
            user=request.user,
            is_active=True
        )
        .first()
    )

    if not profile:

        return Response(
            {
                "success": False,
                "message": "Partner account not found."
            },
            status=403
        )

    device, created = (
        PartnerDeviceToken.objects
        .update_or_create(
            token=token,

            defaults={
                "user": request.user,
                "store": profile.store,
                "is_active": True,
            }
        )
    )

    return Response(
        {
            "success": True,
            "created": created,
            "message": "Partner FCM token saved."
        }
    )

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def partner_push_diagnostic(request):

    data = request.data

    stage = str(data.get("stage", "UNKNOWN"))[:100]
    error_name = str(data.get("error_name", ""))[:200]
    error_message = str(data.get("error_message", ""))[:1000]
    error_stack = str(data.get("error_stack", ""))[:3000]

    user_agent = request.META.get("HTTP_USER_AGENT", "Unknown")

    logger.error(
        "\n"
        "========== LOKA PARTNER WEB PUSH DIAGNOSTIC ==========\n"
        "Partner User ID: %s\n"
        "Stage: %s\n"
        "Error Name: %s\n"
        "Error Message: %s\n"
        "Error Stack: %s\n"
        "Browser: %s\n"
        "Permission: %s\n"
        "Service Worker Support: %s\n"
        "Online: %s\n"
        "Page URL: %s\n"
        "======================================================",
        request.user.id,
        stage,
        error_name,
        error_message,
        error_stack,
        user_agent,
        data.get("permission", "Unknown"),
        data.get("service_worker_supported", "Unknown"),
        data.get("online", "Unknown"),
        str(data.get("page_url", ""))[:300],
    )

    return Response({
        "success": True,
        "message": "Diagnostic logged."
    })


@login_required
def partner_product_edit(request, product_id):
    profile = getattr(request.user, "store_partner_profile", None)

    if not profile or not profile.is_active:
        logout(request)
        return redirect("partner_login")

    store = profile.store

    product = get_object_or_404(
        Product,
        id=product_id,
        store=store
    )

    # Active subcategories belonging to this product's category
    subcategories = (
        store.subcategories
        .filter(
            category=product.category,
            is_active=True
        )
        .order_by("priority", "name")
    )

    if request.method == "POST":
        # -----------------------------
        # SUBCATEGORY
        # -----------------------------
        subcategory_id = request.POST.get("subcategory", "").strip()

        if subcategory_id:
            subcategory = get_object_or_404(
                store.subcategories,
                id=subcategory_id,
                category=product.category,
                is_active=True
            )
            product.subcategory = subcategory
        else:
            product.subcategory = None


        # -----------------------------
        # FOOD TYPE
        # -----------------------------
        food_type = request.POST.get("food_type", "").strip().upper()

        if food_type not in ("VEG", "NON_VEG"):
            return render(
                request,
                "partner_product_edit.html",
                {
                    "product": product,
                    "store": store,
                    "subcategories": subcategories,
                    "error_message": "Please select Veg or Non-Veg."
                },
                status=400
            )

        product.food_type = food_type
        product.name = request.POST.get("name", "").strip()
        product.price = request.POST.get("price") or product.price
        product.discount_price = (
            request.POST.get("discount_price") or None
        )
        product.description = request.POST.get(
            "description",
            ""
        ).strip()



        product.is_active = request.POST.get("is_active") == "on"
        product.upi_only = request.POST.get("upi_only") == "on"

        product.unavailable_10_12 = (
            request.POST.get("unavailable_10_12") == "on"
        )
        product.unavailable_12_3 = (
            request.POST.get("unavailable_12_3") == "on"
        )
        product.unavailable_3_630 = (
            request.POST.get("unavailable_3_630") == "on"
        )
        product.unavailable_630_9 = (
            request.POST.get("unavailable_630_9") == "on"
        )

        if request.FILES.get("image"):
            product.image = request.FILES["image"]

        product.save()

        messages.success(request, "Product updated successfully.")
        return redirect("partner_dashboard")

    subcategories = SubCategory.objects.filter(
        category=product.category,
        is_active=True
    ).order_by("priority", "name")

    return render(
        request,
        "partner_product_edit.html",
        {
            "product": product,
            "store": store,
            "subcategories": subcategories,
        }
    )

@login_required
def partner_store_details(request):
    profile = getattr(request.user, "store_partner_profile", None)

    if not profile or not profile.is_active:
        logout(request)
        return redirect("partner_login")

    store = profile.store

    if request.method == "POST":

        # -----------------------------
        # STORE DETAILS
        # -----------------------------

        store.name = request.POST.get("name", "").strip()
        store.description = request.POST.get("description", "").strip()

        category_id = request.POST.get("category")

        if category_id:
            category = get_object_or_404(
                Category,
                id=category_id
            )

            # Update primary/default category
            store.category = category

        if request.FILES.get("image"):
            store.image = request.FILES["image"]

        store.save()

        # Ensure the new primary category is also assigned
        # to the store's multiple customer-facing categories.
        if category_id:
            store.categories.add(category)

        # -----------------------------
        # STORE TIMINGS
        # -----------------------------

        days = [
            (0, "Monday"),
            (1, "Tuesday"),
            (2, "Wednesday"),
            (3, "Thursday"),
            (4, "Friday"),
            (5, "Saturday"),
            (6, "Sunday"),
        ]

        for day_number, day_name in days:
            is_closed = request.POST.get(f"closed_{day_name}") == "on"

            open_time = request.POST.get(f"open_time_{day_name}")
            close_time = request.POST.get(f"close_time_{day_name}")

            timing, created = StoreTiming.objects.get_or_create(
                store=store,
                day=day_number,
                defaults={
                    "open_time": open_time or "10:00",
                    "close_time": close_time or "21:00",
                    "is_closed": is_closed,
                },
            )

            if not created:
                timing.open_time = open_time or timing.open_time
                timing.close_time = close_time or timing.close_time
                timing.is_closed = is_closed

                timing.save(
                    update_fields=[
                        "open_time",
                        "close_time",
                        "is_closed",
                    ]
                )

        return redirect("partner_store_details")

    categories = Category.objects.all().order_by("name")

    days = [
        (0, "Monday"),
        (1, "Tuesday"),
        (2, "Wednesday"),
        (3, "Thursday"),
        (4, "Friday"),
        (5, "Saturday"),
        (6, "Sunday"),
    ]

    timings = StoreTiming.objects.filter(store=store)

    timing_map = {
        timing.day: timing
        for timing in timings
    }

    timing_rows = []

    for day_number, day_name in days:
        timing = timing_map.get(day_number)

        timing_rows.append({
            "day": day_name,
            "day_number": day_number,
            "open_time": (
                timing.open_time.strftime("%H:%M")
                if timing
                else "10:00"
            ),
            "close_time": (
                timing.close_time.strftime("%H:%M")
                if timing
                else "21:00"
            ),
            "is_closed": (
                timing.is_closed
                if timing
                else False
            ),
        })

    return render(
        request,
        "partner_store_details.html",
        {
            "store": store,
            "categories": categories,
            "timing_map": timing_map,
            "days": days,
            "timing_rows": timing_rows,
        },
    )

@login_required
def partner_toggle_store_status(request):
    profile = getattr(request.user, "store_partner_profile", None)

    if not profile or not profile.is_active:
        logout(request)
        return redirect("partner_login")

    store = profile.store

    if request.method != "POST":
        return redirect("partner_dashboard")

    store.partner_closed = not store.partner_closed
    store.save(update_fields=["partner_closed"])

    return redirect("partner_dashboard")


@login_required
def partner_summary(request):

    profile = getattr(request.user, "store_partner_profile", None)

    if not profile or not profile.is_active:
        logout(request)
        return redirect("partner_login")

    store = profile.store

    today = timezone.localdate()

    # -----------------------------
    # DATE FILTER
    # -----------------------------

    period = request.GET.get("period", "today")

    start_date = today
    end_date = today

    if period == "today":

        start_date = today
        end_date = today

    elif period == "week":

        start_date = today - timedelta(days=today.weekday())
        end_date = today

    elif period == "month":

        start_date = today.replace(day=1)
        end_date = today

    elif period == "overall":

        start_date = None
        end_date = None

    elif period == "custom":

        custom_start = request.GET.get("start_date")
        custom_end = request.GET.get("end_date")

        if custom_start:
            try:
                start_date = timezone.datetime.strptime(
                    custom_start,
                    "%Y-%m-%d"
                ).date()
            except ValueError:
                start_date = today

        if custom_end:
            try:
                end_date = timezone.datetime.strptime(
                    custom_end,
                    "%Y-%m-%d"
                ).date()
            except ValueError:
                end_date = today

    # -----------------------------
    # DELIVERED ORDERS
    # -----------------------------

    orders = Order.objects.filter(
        store=store,
        status="DELIVERED"
    )

    if start_date:
        orders = orders.filter(
            created_at__date__gte=start_date
        )

    if end_date:
        orders = orders.filter(
            created_at__date__lte=end_date
        )

    # -----------------------------
    # TOTAL ORDERS
    # -----------------------------

    total_orders = orders.count()

    # -----------------------------
    # TOTAL SALES + PLATFORM COMMISSION
    # -----------------------------

    total_sales = Decimal("0.00")
    platform_commission = Decimal("0.00")

    orders = orders.prefetch_related("items")

    for order in orders:

        order_store_sales = Decimal("0.00")

        for item in order.items.all():

            store_price = (
                item.store_price
                if item.store_price is not None
                else item.price
            )

            order_store_sales += (
                Decimal(str(store_price)) * item.quantity
            )

        total_sales += order_store_sales

        order_commission = (
            Decimal(str(order.commission_percent or 0))
            / Decimal("100")
        )

        platform_commission += (
            order_store_sales * order_commission
        )

    if total_orders:
        aov = total_sales / Decimal(total_orders)
    else:
        aov = Decimal("0")

    commission_percent = (
        store.commission_percent or Decimal("0")
    )

    store_income = total_sales - platform_commission

    # -----------------------------
    # STORE INCOME
    # -----------------------------

    store_income = total_sales - platform_commission

    context = {
        "store": store,

        "period": period,

        "start_date": start_date,
        "end_date": end_date,

        "total_orders": total_orders,
        "total_sales": total_sales,
        "aov": aov,

        "commission_percent": commission_percent,
        "platform_commission": platform_commission,
        "store_income": store_income,

        "simple_navbar": False,
        "show_navbar": False,
        "show_floating_cart": False,
    }

    return render(
        request,
        "partner_summary.html",
        context
    )

@login_required
def partner_products(request):

    profile = getattr(
        request.user,
        "store_partner_profile",
        None
    )

    if not profile or not profile.is_active:
        logout(request)
        return redirect("partner_login")

    store = profile.store

    products = (
        Product.objects
        .filter(store=store)
        .select_related(
            "category",
            "subcategory"
        )
        .order_by(
            "category__name",
            "name"
        )
    )

    # Only show subcategories that have products
    # belonging to this store.
    subcategories = (
        SubCategory.objects
        .filter(
            is_active=True,
            products__store=store
        )
        .distinct()
        .order_by(
            "priority",
            "name"
        )
    )

    return render(
        request,
        "partner_products.html",
        {
            "store": store,
            "products": products,
            "subcategories": subcategories,
            "simple_navbar": False,
            "show_navbar": False,
            "show_floating_cart": False,
        }
    )


@login_required
def partner_product_add(request):
    profile = getattr(request.user, "store_partner_profile", None)

    if not profile or not profile.is_active:
        logout(request)
        return redirect("partner_login")

    store = profile.store

    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        category_id = request.POST.get("category")
        subcategory_id = request.POST.get("subcategory")
        food_type = request.POST.get("food_type", "").upper()

        price = request.POST.get("price") or 0
        discount_price = request.POST.get("discount_price") or None
        description = request.POST.get("description", "").strip()

        category = get_object_or_404(
            store.categories,
            id=category_id
        )

        # Validate food type
        if food_type not in ("VEG", "NON_VEG"):
            messages.error(request, "Please select Veg or Non-Veg.")
            return redirect("partner_product_add")

        # Validate subcategory belongs to the selected category
        subcategory = None

        if subcategory_id:
            subcategory = get_object_or_404(
                store.subcategories,
                id=subcategory_id,
                category=category,
                is_active=True
            )

        product = Product(
            name=name,
            store=store,
            category=category,
            subcategory=subcategory,
            food_type=food_type,
            price=price,
            discount_price=discount_price,
            description=description,

            is_active=request.POST.get("is_active") == "on",
            is_featured=request.POST.get("is_featured") == "on",
            is_hero=request.POST.get("is_hero") == "on",
            upi_only=request.POST.get("upi_only") == "on",

            unavailable_10_12=request.POST.get("unavailable_10_12") == "on",
            unavailable_12_3=request.POST.get("unavailable_12_3") == "on",
            unavailable_3_630=request.POST.get("unavailable_3_630") == "on",
            unavailable_630_9=request.POST.get("unavailable_630_9") == "on",
        )

        if request.FILES.get("image"):
            product.image = request.FILES["image"]

        product.save()

        messages.success(request, "Product added successfully.")
        return redirect("partner_products")

    categories = store.categories.all().order_by("name")

    subcategories = (
        store.subcategories
        .filter(is_active=True)
        .select_related("category")
        .order_by(
            "category__name",
            "priority",
            "name"
        )
    )

    return render(
        request,
        "partner_product_add.html",
        {
            "store": store,
            "categories": categories,
            "subcategories": subcategories,
        }
    )

@login_required
def partner_product_delete(request, product_id):
    profile = getattr(request.user, "store_partner_profile", None)

    if not profile or not profile.is_active:
        logout(request)
        return redirect("partner_login")

    store = profile.store

    product = get_object_or_404(
        Product,
        id=product_id,
        store=store
    )

    if request.method != "POST":
        return redirect("partner_products")

    product.delete()

    return JsonResponse({
        "success": True
    })

def customer_coupons(request):
    """
    Display coupons assigned to the logged-in customer.
    """

    customer = get_logged_in_customer(request)

    if not customer:
        return redirect("customer_login")

    coupons = (
        Coupon.objects
        .filter(
            customer=customer,
            is_active=True
        )
        .order_by("-created_at")
    )

    coupon_data = []

    for coupon in coupons:

        used = CouponUsage.objects.filter(
            coupon=coupon,
            phone=customer.phone
        ).exists()

        expired = (
            timezone.now() > coupon.valid_to
        )

        not_started = (
            timezone.now() < coupon.valid_from
        )

        if used:
            status = "USED"

        elif expired:
            status = "EXPIRED"

        elif not_started:
            status = "UPCOMING"

        else:
            status = "AVAILABLE"

        coupon_data.append({
            "coupon": coupon,
            "used": used,
            "expired": expired,
            "not_started": not_started,
            "status": status,
        })

    return render(
        request,
        "customer_coupons.html",
        {
            "customer": customer,
            "coupon_data": coupon_data,
            "show_navbar": False,
            "simple_navbar": False,
            "show_floating_cart": False,
        }
    )


@require_GET
def check_app_version(request):

    try:
        settings = AppUpdateSettings.objects.first()

        if not settings or not settings.is_enabled:
            return JsonResponse({
                "success": True,
                "update_enabled": False,
                "update_available": False,
                "force_update": False,
            })

        version_code = request.GET.get("version_code")

        if version_code is None:
            return JsonResponse({
                "success": False,
                "message": "version_code is required."
            }, status=400)

        try:
            installed_version = int(version_code)
        except (ValueError, TypeError):
            return JsonResponse({
                "success": False,
                "message": "Invalid version_code."
            }, status=400)

        update_available = (
            installed_version < settings.latest_version_code
        )

        force_update = (
            installed_version < settings.minimum_supported_version
        )

        return JsonResponse({
            "success": True,
            "update_enabled": True,
            "update_available": update_available,
            "force_update": force_update,
            "installed_version_code": installed_version,
            "latest_version_code": settings.latest_version_code,
            "latest_version_name": settings.latest_version_name,
            "minimum_supported_version": settings.minimum_supported_version,
            "update_title": settings.update_title,
            "update_message": settings.update_message,
        })

    except Exception:
        return JsonResponse({
            "success": False,
            "message": "Unable to check app version."
        }, status=500)

@require_GET
def app_download_settings(request):

    try:
        settings = AppUpdateSettings.objects.first()

        if not settings:
            return JsonResponse({
                "success": True,
                "show_download_popup": False
            })

        return JsonResponse({
            "success": True,
            "show_download_popup": settings.show_download_popup,
            "download_popup_interval_days": settings.download_popup_interval_days,
            "download_title": settings.download_title,
            "download_message": settings.download_message,
            "latest_version_code": settings.latest_version_code,
        })

    except Exception:
        return JsonResponse({
            "success": False,
            "message": "Unable to load download settings."
        }, status=500)


# =====================================================
# CUSTOMER FUNNEL - ACTIVITY TRACKING
# =====================================================

from django.views.decorators.http import require_POST
from django.http import JsonResponse
from django.utils import timezone
from django.db import transaction
from datetime import timedelta
import json


@require_POST
def track_customer_activity(request):
    import uuid
    from datetime import timedelta

    try:
        data = json.loads(request.body or "{}")

        visitor_key = str(data.get("visitor_key", "")).strip()

        if not visitor_key or len(visitor_key) > 40:
            return JsonResponse({
                "success": False,
                "message": "Invalid visitor key"
            }, status=400)

        customer = get_logged_in_customer(request)

        path = str(data.get("path", "/"))[:500]
        now = timezone.now()

        with transaction.atomic():

            # Prevent simultaneous session creation for the same visitor.
            from django.db import connection
            import hashlib

            lock_key = int.from_bytes(
                hashlib.sha256(visitor_key.encode()).digest()[:8],
                byteorder="big",
                signed=True
            )

            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_advisory_xact_lock(%s)",
                    [lock_key]
                )

            # Find the latest active session for this browser.
            analytics_session = (
                CustomerSession.objects
                .filter(
                    visitor_key=visitor_key,
                    last_activity_at__gte=now - timedelta(minutes=30)
                )
                .order_by("-started_at")
                .first()
            )

            # Handle an older tracking record created before
            # visitor_key was introduced.
            if not analytics_session:
                legacy_session = (
                    CustomerSession.objects
                    .filter(
                        session_key=visitor_key,
                        visitor_key=""
                    )
                    .first()
                )

                if legacy_session:
                    legacy_session.visitor_key = visitor_key
                    legacy_session.session_key = str(uuid.uuid4())
                    legacy_session.save(
                        update_fields=["visitor_key", "session_key"]
                    )

                    analytics_session = legacy_session

            # Create a new browsing session if none is active.
            created = False

            if not analytics_session:
                analytics_session = CustomerSession.objects.create(
                    session_key=str(uuid.uuid4()),
                    visitor_key=visitor_key,
                    customer=customer,
                    phone=customer.phone if customer else "",
                    last_path=path,
                    device_type=str(data.get("device_type", ""))[:30],
                    browser=str(data.get("browser", ""))[:100],
                    user_agent=request.META.get(
                        "HTTP_USER_AGENT", ""
                    )[:1000],
                )

                created = True

            # Link anonymous browsing to the logged-in customer.
            if customer:
                analytics_session.customer = customer
                analytics_session.phone = customer.phone

            # Calculate active browsing time.
            # Ignore hidden-tab time and long gaps.
            if analytics_session.last_ping_at and not data.get("resume"):
                elapsed = (
                    now - analytics_session.last_ping_at
                ).total_seconds()

                active_seconds = min(max(elapsed, 0), 20)

                analytics_session.active_seconds += int(active_seconds)

            analytics_session.last_ping_at = now
            analytics_session.last_activity_at = now
            analytics_session.last_path = path

            analytics_session.save()

            # Record a visit for every new browsing session.
            if created:
                CustomerActivity.objects.create(
                    session=analytics_session,
                    event_type="VISIT",
                    path=path
                )

            # Record additional funnel events when explicitly requested.
            event_type = str(data.get("event_type", "")).upper().strip()

            allowed_events = {
                "EXPLORE",
                "PRODUCT_VIEW",
                "ADD_TO_CART",
                "CHECKOUT",
                "ORDER_PLACED",
            }

            if event_type in allowed_events:

                # Prevent duplicate successful-order events.
                if event_type == "ORDER_PLACED":
                    metadata = data.get("metadata", {})

                    if not isinstance(metadata, dict):
                        metadata = {}

                    order_id = str(metadata.get("order_id", "")).strip()

                    if not order_id:
                        return JsonResponse({
                            "success": False,
                            "message": "Order ID is required."
                        }, status=400)

                    already_tracked = CustomerActivity.objects.filter(
                        session=analytics_session,
                        event_type="ORDER_PLACED",
                        metadata__order_id=order_id
                    ).exists()

                    if already_tracked:
                        return JsonResponse({
                            "success": True,
                            "duplicate": True
                        })

                # Prevent repeated checkout events in the same session.
                if event_type == "CHECKOUT":
                    already_tracked = CustomerActivity.objects.filter(
                        session=analytics_session,
                        event_type="CHECKOUT"
                    ).exists()

                    if already_tracked:
                        return JsonResponse({
                            "success": True,
                            "duplicate": True
                        })

                store_id = data.get("store_id")
                product_id = data.get("product_id")

                store = None
                product = None

                if store_id:
                    store = Store.objects.filter(id=store_id).first()

                if product_id:
                    product = Product.objects.filter(id=product_id).first()

                CustomerActivity.objects.create(
                    session=analytics_session,
                    event_type=event_type,
                    store=store,
                    product=product,
                    path=path,
                    metadata=data.get("metadata", {})
                        if isinstance(data.get("metadata", {}), dict)
                        else {}
                )

            

            

        return JsonResponse({
            "success": True,
            "session_id": analytics_session.session_key,
            "new_session": created
        })

    except Exception as e:
        logger.exception(
            "Customer funnel tracking failed: %s", e
        )

        return JsonResponse({
            "success": False
        }, status=500)

@require_POST
def request_account_deletion_otp(request):

    customer = get_logged_in_customer(request)

    if not customer:
        return JsonResponse({
            "success": False,
            "message": "Please log in again."
        }, status=401)

    phone = customer.phone

    # Do not allow deletion while an order is being processed.
    active_order = Order.objects.filter(
        phone=phone
    ).exclude(
        status__in=["DELIVERED", "FAILED", "CANCELLED"]
    ).exists()

    if active_order:
        return JsonResponse({
            "success": False,
            "message": (
                "You have an active order. "
                "Please wait until it is completed before deleting your account."
            )
        }, status=400)

    latest_otp = CustomerOTP.objects.filter(
        phone=phone,
        purpose="DELETE"
    ).order_by("-created_at").first()

    # 30-second cooldown
    if latest_otp:
        seconds = (
            timezone.now() - latest_otp.created_at
        ).total_seconds()

        if seconds < 30:
            return JsonResponse({
                "success": False,
                "message": "Please wait before requesting another OTP."
            }, status=429)

    otp = str(random.randint(100000, 999999))

    expires_at = timezone.now() + timedelta(minutes=5)

    CustomerOTP.objects.filter(
        phone=phone,
        purpose="DELETE",
        is_used=False
    ).update(is_used=True)

    new_otp = CustomerOTP.objects.create(
        phone=phone,
        otp=make_password(otp),
        purpose="DELETE",
        expires_at=expires_at
    )

    whatsapp_response = send_whatsapp_login_otp(
        phone,
        otp
    )

    if whatsapp_response is None or not whatsapp_response.ok:

        new_otp.delete()

        return JsonResponse({
            "success": False,
            "message": "Unable to send OTP. Please try again."
        }, status=500)

    request.session["pending_delete_customer_id"] = customer.id
    request.session["pending_delete_phone"] = phone
    request.session.modified = True

    return JsonResponse({
        "success": True,
        "message": "OTP sent successfully to your registered WhatsApp number."
    })

@require_POST
def confirm_account_deletion(request):

    customer_id = request.session.get(
        "pending_delete_customer_id"
    )

    original_phone = request.session.get(
        "pending_delete_phone"
    )

    logged_in_customer_id = request.session.get(
        "customer_id"
    )

    if (
        not customer_id
        or not original_phone
        or str(customer_id) != str(logged_in_customer_id)
    ):
        return JsonResponse({
            "success": False,
            "message": "Your session has expired. Please try again."
        }, status=401)

    customer = Customer.objects.filter(
        id=customer_id,
        phone=original_phone,
        is_active=True
    ).first()

    if not customer:
        return JsonResponse({
            "success": False,
            "message": "Customer account not found."
        }, status=404)

    entered_otp = (request.POST.get("otp") or "").strip()

    if not entered_otp.isdigit() or len(entered_otp) != 6:
        return JsonResponse({
            "success": False,
            "message": "Enter a valid 6-digit OTP."
        }, status=400)

    otp_record = CustomerOTP.objects.filter(
        phone=original_phone,
        purpose="DELETE",
        is_used=False
    ).order_by("-created_at").first()

    if not otp_record:
        return JsonResponse({
            "success": False,
            "message": "OTP not found. Please request a new OTP."
        }, status=400)

    if otp_record.is_expired():
        return JsonResponse({
            "success": False,
            "message": "OTP expired. Please request a new OTP."
        }, status=400)

    if otp_record.attempts >= 3:
        return JsonResponse({
            "success": False,
            "message": "Too many attempts. Please request a new OTP."
        }, status=400)

    if not check_password(entered_otp, otp_record.otp):

        otp_record.attempts += 1
        otp_record.save(update_fields=["attempts"])

        return JsonResponse({
            "success": False,
            "message": "Incorrect OTP. Please try again."
        }, status=400)

    # Check again in case an order was placed during verification.
    active_order = Order.objects.filter(
        phone=original_phone
    ).exclude(
        status__in=["DELIVERED", "FAILED", "CANCELLED"]
    ).exists()

    if active_order:
        return JsonResponse({
            "success": False,
            "message": "Please complete your active order before deleting your account."
        }, status=400)

    # Stable anonymous identifier for historical analytics.
    anonymous_phone = f"D{customer.id:09d}"

    with transaction.atomic():

        # ------------------------------------------------
        # 1. PRESERVE ORDERS, ANONYMISE CUSTOMER PII
        # ------------------------------------------------

        Order.objects.filter(
            phone=original_phone
        ).update(
            customer_name="Deleted Customer",
            phone=anonymous_phone,
            address="Address removed",
            customer_note="",
            latitude=None,
            longitude=None,
            delivery_otp=None,
            delivery_otp_sent_at=None
        )

        # ------------------------------------------------
        # 2. PRESERVE CHECKOUT ANALYTICS
        # ------------------------------------------------

        CheckoutLead.objects.filter(
            phone=original_phone
        ).update(
            name="Deleted Customer",
            phone=anonymous_phone,
            address=""
        )

        # ------------------------------------------------
        # 3. PRESERVE FUNNEL ANALYTICS
        # ------------------------------------------------

        CustomerSession.objects.filter(
            phone=original_phone
        ).update(
            customer=None,
            phone=anonymous_phone,
            user_agent=""
        )

        # ------------------------------------------------
        # 4. DELETE PERSONAL DEVICE INFORMATION
        # ------------------------------------------------

        DeviceToken.objects.filter(
            phone=original_phone
        ).delete()

        # ------------------------------------------------
        # 5. DELETE SAVED ADDRESSES AND FAVORITES
        # ------------------------------------------------

        CustomerAddress.objects.filter(
            customer=customer
        ).delete()

        FavoriteOrder.objects.filter(
            customer=customer
        ).delete()

        # ------------------------------------------------
        # 6. REMOVE OLD OTP RECORDS
        # ------------------------------------------------

        CustomerOTP.objects.filter(
            phone=original_phone
        ).delete()

        # ------------------------------------------------
        # 7. ANONYMISE CUSTOMER ACCOUNT
        # ------------------------------------------------

        customer.name = "Deleted Customer"
        customer.phone = anonymous_phone
        customer.email = ""
        customer.referral_code = f"DEL{customer.id}"
        customer.gender = None
        customer.date_of_birth = None
        customer.is_active = False
        customer.is_verified = False
        customer.last_login_at = None

        customer.save(update_fields=[
            "name",
            "phone",
            "email",
            "referral_code",
            "gender",
            "date_of_birth",
            "is_active",
            "is_verified",
            "last_login_at",
            "updated_at"
        ])

    # ------------------------------------------------
    # 8. LOG OUT CUSTOMER
    # ------------------------------------------------

    request.session.flush()

    return JsonResponse({
        "success": True,
        "message": "Your LOKA account has been deleted successfully.",
        "redirect_url": "/"
    })
