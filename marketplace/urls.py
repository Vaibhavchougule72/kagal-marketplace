from django.urls import path
from . import views
from .views import save_fcm_token
from django.views.generic import TemplateView
from django.conf.urls.i18n import set_language
from .views import (
    partner_login,
    partner_dashboard,
    partner_logout,
    partner_order_detail,
    partner_order_action,
    save_partner_fcm_token,
)

from .partner_push import firebase_messaging_service_worker

urlpatterns = [
    path('', views.home, name='home'),


    path('stores/', views.all_stores, name='all_stores'),
    path('store/<int:store_id>/', views.store_detail, name='store_detail'),

    path('category/<int:category_id>/', views.category_detail, name='category_detail'),
    path('category/<int:category_id>/stores/', views.category_stores, name='category_stores'),
    path('category/<int:category_id>/products/', views.category_products, name='category_products'),
    path('cart/', views.view_cart, name='view_cart'),
    path('add-to-cart/<int:product_id>/', views.add_to_cart, name='add_to_cart'),
    path('decrease-cart/<str:product_id>/', views.decrease_cart, name='decrease_cart'),
    path('remove-from-cart/<str:product_id>/', views.remove_from_cart, name='remove_from_cart'),
    path('checkout/', views.checkout, name='checkout'),
    path('order-success/<int:order_id>/', views.order_success, name='order_success'),
    path('order/<int:order_id>/tracking/', views.order_tracking, name='order_tracking'),
    path(
        "submit-rating/<int:order_id>/",
        views.submit_rating,
        name="submit_rating"
    ),
    path('my-orders/', views.my_orders, name='my_orders'),
    path('search/', views.search_products, name='search_products'),
    path('search-suggestions/', views.search_suggestions, name='search_suggestions'),
    path("calculate-delivery/", views.calculate_delivery, name="calculate_delivery"),
    path(
        "store-delivery-info/<int:store_id>/",
        views.store_delivery_info,
        name="store_delivery_info"
    ),
    #path('verify-otp/<int:pending_id>/', views.verify_otp, name='verify_otp'),
    #path('resend-otp/<int:pending_id>/', views.resend_otp, name='resend_otp'),
    path("upi_payment/", views.upi_payment, name="upi_payment"),
    path("payment-success/", views.payment_success, name="payment_success"),
    path("cancel-order/<int:order_id>/", views.cancel_order, name="cancel_order"),
    path('invoice/<int:order_id>/', views.generate_invoice, name='generate_invoice'),
    path("faqs/", views.faqs, name="faqs"),
    path("return-policy/", views.return_policy, name="return_policy"),
    path("delivery-info/", views.delivery_info, name="delivery_info"),
    path("check-free-delivery/", views.check_free_delivery, name="check_free_delivery"),
    path("add-bundle/<int:bundle_id>/", views.add_bundle_to_cart, name="add_bundle"),
    path(
        "combo/<int:combo_id>/",
        views.combo_detail,
        name="combo_detail"
    ),
    #path(
    #    "send-delivery-otp/<int:order_id>/",
    #    views.send_delivery_otp,
    #    name="send_delivery_otp"
    #),
    path("admin-dashboard/", views.admin_dashboard, name="admin_dashboard"),
    path("apply-coupon/", views.apply_coupon, name="apply_coupon"),
    path("test-cache/", views.test_cache, name="test_cache"),
    path('set-language/', set_language, name='set_language'),
    path(
        "delivery-dashboard/",
        views.delivery_dashboard,
        name="delivery_dashboard"
    ),
    path("store-dashboard/", views.store_dashboard, name="store_dashboard"),
    path('privacy-policy/', views.privacy_policy, name='privacy_policy'),
    path("rider-dashboard/", views.rider_dashboard, name="rider_dashboard"),
    path(
        "rider/order/<int:order_id>/",
        views.rider_order_detail,
        name="rider_order_detail"
    ),
    path(
        "rider/update-status/<int:order_id>/<str:new_status>/",
        views.rider_update_status,
        name="rider_update_status"
    ),
    path(
        "rider/earning/",
        views.rider_earning,
        name="rider_earning"
    ),
    path(
        "rider-login/",
        views.rider_login,
        name="rider_login"
    ),
    path(
        "rider-logout/",
        views.rider_logout,
        name="rider_logout"
    ),
    path(
        "rider/toggle-availability/",
        views.toggle_rider_availability,
        name="toggle_rider_availability"
    ),
    path(
        "rider/location/<int:order_id>/",
        views.update_rider_location,
        name="update_rider_location"
    ),
    path("download-app/", views.download_app, name="download_app"),
    # =====================================================
    # LOKA APP UPDATE APIs
    # =====================================================

    path(
        "api/check-app-version/",
        views.check_app_version,
        name="check_app_version"
    ),

    path(
        "api/app-download-settings/",
        views.app_download_settings,
        name="app_download_settings"
    ),
    path(
        "razorpay/webhook/",
        views.razorpay_webhook,
        name="razorpay_webhook"
    ),
    path(
        "check-payment-status/",
        views.check_payment_status,
        name="check_payment_status"
    ),
    path(
        "upi_payment/",
        views.upi_payment,
        name="upi_payment"
    ),
    path(
        "submit-rating/<int:order_id>/",
        views.submit_rating,
        name="submit_rating"
    ),
    path(
        'save-fcm-token/',
        save_fcm_token
    ),
    path(
        "pending-orders-dashboard/",
        views.pending_orders_dashboard,
        name="pending_orders_dashboard"
    ),
    path(
        "save-checkout-lead/",
        views.save_checkout_lead,
        name="save_checkout_lead"
    ),

    path(
        "income-expense-dashboard/",
        views.income_expense_dashboard,
        name="income_expense_dashboard"
    ),
    path(
        "store-orders-dashboard/",
        views.store_orders_dashboard,
        name="store_orders_dashboard"
    ),

    path(
        "store-orders-pdf/",
        views.store_orders_pdf,
        name="store_orders_pdf"
    ),
    path(
        "cross-sell-status/",
        views.cross_sell_status,
        name="cross_sell_status"
    ),

    path(
        "orders-dashboard/",
        views.orders_dashboard,
        name="orders_dashboard"
    ),
    path(
        "orders-dashboard/customers/",
        views.orders_dashboard_customers,
        name="orders_dashboard_customers"
    ),
    path(
        "cross-sell-popup/",
        views.cross_sell_popup,
        name="cross_sell_popup"
    ),
    path(
        "replace-cart/<int:product_id>/",
        views.replace_cart,
        name="replace_cart",
    ),
    path('rider-location/<int:order_id>/', views.get_rider_location, name='get_rider_location'),
    path(
        "order-status/<int:order_id>/",
        views.order_status_api,
        name="order_status_api",
    ),
    path(
        "order-tracking-content/<int:order_id>/",
        views.order_tracking_partial,
        name="order_tracking_partial",
    ),

    path(
        "rider/save-fcm-token/",
        views.save_rider_fcm_token,
        name="save_rider_fcm_token"
    ),

    path(
        "customer-notifications/",
        views.customer_notifications_dashboard,
        name="customer_notifications_dashboard"
    ),

    path(
        "partner-push-diagnostic/",
        views.partner_push_diagnostic,
        name="partner_push_diagnostic"
    ),
    path(
        "customer-notifications/send/",
        views.send_notification,
        name="send_notification"
    ),

    path(
        "customer-notifications/dashboard-data/",
        views.notification_dashboard_data,
        name="notification_dashboard_data"
    ),

    path(
        "customer-notifications/history/",
        views.notification_history,
        name="notification_history"
    ),

    path(
        "customer-notifications/<int:pk>/",
        views.notification_detail,
        name="notification_detail"
    ),

    path(
        "customer-notifications/<int:pk>/duplicate/",
        views.duplicate_notification_view,
        name="duplicate_notification"
    ),

    path(
        "customer-notifications/<int:pk>/delete/",
        views.delete_notification_view,
        name="delete_notification"
    ),
    path(
        "orders/<int:order_id>/complaint/",
        views.file_complaint,
        name="file_complaint",
    ),
    path(
        "complaint/<int:complaint_id>/success/",
        views.complaint_success,
        name="complaint_success",
    ),
    path(
        "complaint/<int:complaint_id>/",
        views.complaint_detail,
        name="complaint_detail",
    ),

    path(
        "save-customer-note/",
        views.save_customer_note,
        name="save_customer_note"
    ),

    # =========================================================
    # CUSTOMER AUTHENTICATION
    # =========================================================

    path(
        "login/",
        views.customer_login,
        name="customer_login"
    ),

    path(
        "send-login-otp/",
        views.send_login_otp,
        name="send_login_otp"
    ),

    path(
        "verify-login-otp/",
        views.customer_otp_page,
        name="verify_login_otp"
    ),

    path(
        "verify-login-otp-submit/",
        views.verify_login_otp,
        name="verify_login_otp_submit"
    ),

    path(
        "register/",
        views.customer_register,
        name="customer_register"
    ),

    path(
        "logout/",
        views.customer_logout,
        name="customer_logout"
    ),
    path(
        "resend-login-otp/",
        views.resend_login_otp,
        name="resend_login_otp"
    ),
    path(
        "my-info/",
        views.my_info,
        name="my_info"
    ),
    path(
        "link-logged-in-fcm-token/",
        views.link_logged_in_fcm_token,
        name="link_logged_in_fcm_token"
    ),

    path(
        "registration-success/",
        views.customer_registration_success,
        name="customer_registration_success"
    ),
    path(
        "orders/<int:order_id>/toggle-favorite/",
        views.toggle_favorite_order,
        name="toggle_favorite_order"
    ),
    path(
        "orders/favorite/<int:favorite_id>/order-again/",
        views.order_again,
        name="order_again"
    ),
    path(
        "loka-money-admin/",
        views.admin_loka_money,
        name="admin_loka_money"
    ),

    path(
        "loka-money-admin/credit/",
        views.admin_credit_loka_money,
        name="admin_credit_loka_money"
    ),

    path(
        "loka-money-admin/debit/",
        views.admin_debit_loka_money,
        name="admin_debit_loka_money"
    ),

    path(
        "loka-money-admin/transactions/",
        views.admin_loka_money_transactions,
        name="admin_loka_money_transactions"
    ),
    path(
        "loka-money/data/",
        views.loka_money_data,
        name="loka_money_data"
    ),
    path("profile/", views.customer_profile, name="customer_profile"),

    path(
        "profile/my-journey/",
        views.my_journey,
        name="my_journey",
    ),

    path(
        "profile/referral-program/",
        views.referral_program,
        name="referral_program",
    ),

    path(
        "partner/login/",
        partner_login,
        name="partner_login"
    ),

    path(
        "partner/",
        partner_dashboard,
        name="partner_dashboard"
    ),

    path(
        "partner/logout/",
        partner_logout,
        name="partner_logout"
    ),
    path(
        "partner/orders/<int:order_id>/",
        partner_order_detail,
        name="partner_order_detail"
    ),

    path(
        "partner/orders/<int:order_id>/action/",
        partner_order_action,
        name="partner_order_action"
    ),
    path(
        "save-partner-fcm-token/",
        save_partner_fcm_token,
        name="save_partner_fcm_token"
    ),
    path(
        "partner/products/<int:product_id>/toggle-availability/",
        views.partner_toggle_product_availability,
        name="partner_toggle_product_availability",
    ),
    path(
        "partner/products/<int:product_id>/edit/",
        views.partner_product_edit,
        name="partner_product_edit",
    ),
    path(
        "partner/store-details/",
        views.partner_store_details,
        name="partner_store_details",
    ),
    path(
        "partner/store-status/toggle/",
        views.partner_toggle_store_status,
        name="partner_toggle_store_status",
    ),
    path(
        "partner/summary/",
        views.partner_summary,
        name="partner_summary",
    ),
    path(
        "partner/products/",
        views.partner_products,
        name="partner_products",
    ),

    path(
        "partner/products/add/",
        views.partner_product_add,
        name="partner_product_add",
    ),
    path(
        "partner/products/<int:product_id>/delete/",
        views.partner_product_delete,
        name="partner_product_delete",
    ),
    path(
        "profile/coupons/",
        views.customer_coupons,
        name="customer_coupons"
    ),
    path(
        "available-coupons/",
        views.available_coupons,
        name="available_coupons"
    ),
    path(
        "firebase-messaging-sw.js",
        firebase_messaging_service_worker,
        name="firebase_messaging_sw"
    ),
    path(
        "track-customer-activity/",
        views.track_customer_activity,
        name="track_customer_activity"
    ),
    path(
        "profile/delete/send-otp/",
        views.request_account_deletion_otp,
        name="request_account_deletion_otp"
    ),

    path(
        "profile/delete/verify/",
        views.confirm_account_deletion,
        name="confirm_account_deletion"
    ),
    path(
        "admin-dashboard/toggle-free-delivery/",
        views.toggle_free_delivery_campaign,
        name="toggle_free_delivery_campaign"
    ),
]



