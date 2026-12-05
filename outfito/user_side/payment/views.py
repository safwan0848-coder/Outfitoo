from decimal import Decimal
import logging

import razorpay
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404, redirect, render

from admin_side.coupon_management.models import Coupon, CouponUsage
from admin_side.variants_management.models import Variant
from user_side.address.models import Address
from user_side.cart.models import Cart, CartItem
from user_side.orders.models import Order, OrderItem

from .models import Payment

logger = logging.getLogger(__name__)


@login_required
def initiate_payment(request):
    pending = request.session.get('pending_razorpay')

    if not pending:
        messages.error(request, "No pending payment found. Please start checkout again.")
        return redirect('checkout')

    context = {
        "razorpay_key": settings.RAZORPAY_KEY_ID.strip(' "\''),
        "razorpay_order_id": pending['razorpay_order_id'],
        "amount": int(pending.get('amount_paise') or int(float(pending['total']) * 100)),   # paise
        "total_display": pending['total'],
    }
    return render(request, "user/payment_page.html", context)


@login_required
def verify_payment(request):
    if request.method != "POST":
        return redirect('checkout')

    razorpay_order_id = request.POST.get("razorpay_order_id")
    razorpay_payment_id = request.POST.get("razorpay_payment_id")
    razorpay_signature = request.POST.get("razorpay_signature")

    if not all([razorpay_order_id, razorpay_payment_id, razorpay_signature]):
        messages.error(request, "Invalid payment request.")
        return redirect('checkout')

    pending = request.session.get('pending_razorpay')
    if not pending or pending.get('razorpay_order_id') != razorpay_order_id:
        messages.error(request, "Payment session mismatch. Please try again.")
        return redirect('checkout')

    snapshot_items = pending.get('items')
    amount_paise = pending.get('amount_paise')
    if not isinstance(snapshot_items, list) or not snapshot_items or amount_paise is None:
        messages.error(request, "Payment session is incomplete. Please start checkout again.")
        return redirect('checkout')

    try:
        amount_paise = int(amount_paise)
    except (TypeError, ValueError):
        messages.error(request, "Payment session is invalid. Please start checkout again.")
        return redirect('checkout')

    try:
        normalized_items = []
        for item in snapshot_items:
            normalized_items.append({
                'cart_item_id': int(item['cart_item_id']),
                'variant_id': int(item['variant_id']),
                'quantity': int(item['quantity']),
                'unit_price': Decimal(str(item['unit_price'])),
            })
            if normalized_items[-1]['quantity'] < 1:
                raise ValueError("invalid quantity")
    except (KeyError, TypeError, ValueError):
        messages.error(request, "Payment session is invalid. Please start checkout again.")
        return redirect('checkout')

    key_id = settings.RAZORPAY_KEY_ID.strip(' "\'')
    key_secret = settings.RAZORPAY_KEY_SECRET.strip(' "\'')
    client = razorpay.Client(auth=(key_id, key_secret))

    try:
        client.utility.verify_payment_signature({
            "razorpay_order_id": razorpay_order_id,
            "razorpay_payment_id": razorpay_payment_id,
            "razorpay_signature": razorpay_signature,
        })
    except Exception:
        logger.warning("Razorpay signature verification failed for order_id=%s", razorpay_order_id)
        messages.error(request, "Payment verification failed. Please try again.")
        return redirect('payment_failed')

    try:
        payment_details = client.payment.fetch(razorpay_payment_id)
    except Exception:
        logger.warning("Razorpay payment fetch failed for order_id=%s payment_id=%s", razorpay_order_id, razorpay_payment_id)
        messages.error(request, "Could not verify payment details. Please contact support if amount was deducted.")
        return redirect('checkout')

    if (
        payment_details.get('order_id') != razorpay_order_id
        or payment_details.get('status') != 'captured'
        or payment_details.get('currency') != 'INR'
        or int(payment_details.get('amount', -1)) != amount_paise
    ):
        logger.warning(
            "Razorpay payment details mismatch for order_id=%s payment_id=%s",
            razorpay_order_id,
            razorpay_payment_id,
        )
        messages.error(request, "Payment verification failed. Please contact support if amount was deducted.")
        return redirect('checkout')

    address = get_object_or_404(Address, id=pending['address_id'], user=request.user)

    coupon = None
    if pending.get('coupon_id'):
        try:
            coupon = Coupon.objects.get(id=pending['coupon_id'])
        except Coupon.DoesNotExist:
            pass

    try:
        with transaction.atomic():
            cart, _ = Cart.objects.select_for_update().get_or_create(user=request.user)

            existing_payment = (
                Payment.objects
                .select_related('order')
                .filter(
                    razorpay_order_id=razorpay_order_id,
                    payment_status='success',
                    order__user=request.user,
                )
                .first()
            )
            if existing_payment and existing_payment.order_id:
                if existing_payment.razorpay_payment_id == razorpay_payment_id:
                    def _clear_pending_session():
                        request.session.pop('pending_razorpay', None)
                        request.session.pop('coupon_id', None)

                    transaction.on_commit(_clear_pending_session)
                    messages.success(request, "Payment already verified. Your order is confirmed.")
                    return redirect('order_success', order_id=existing_payment.order_id)

                logger.error(
                    "Razorpay order already fulfilled with a different payment ID; not creating duplicate order. order_id=%s existing_payment_id=%s incoming_payment_id=%s user_id=%s",
                    razorpay_order_id,
                    existing_payment.razorpay_payment_id,
                    razorpay_payment_id,
                    request.user.id,
                )
                messages.error(
                    request,
                    "This payment was already processed for a different payment reference. Please contact support with payment reference: "
                    + razorpay_payment_id,
                )
                return redirect('checkout')

            variant_ids = sorted({item['variant_id'] for item in normalized_items})
            locked_variants = {
                v.id: v for v in Variant.objects.select_for_update().filter(id__in=variant_ids).order_by('id')
            }

            for item in normalized_items:
                variant = locked_variants.get(item['variant_id'])
                if variant is None or variant.stock < item['quantity']:
                    logger.error(
                        "Razorpay payment captured but stock unavailable; order not created. order_id=%s payment_id=%s user_id=%s variant_id=%s requested_qty=%s",
                        razorpay_order_id,
                        razorpay_payment_id,
                        request.user.id,
                        item['variant_id'],
                        item['quantity'],
                    )
                    messages.error(
                        request,
                        "Payment was received, but an item is no longer available. Your order was not placed. Please contact support with payment reference: "
                        + razorpay_payment_id,
                    )
                    return redirect('payment_failed')

            order = Order.objects.create(
                user=request.user,
                shipping_address=address,
                payment_method='razorpay',
                subtotal=Decimal(str(pending['subtotal'])),
                tax_amount=Decimal(str(pending['tax'])),
                discount_amount=Decimal(str(pending['discount'])),
                delivery_charge=Decimal(str(pending['delivery'])),
                total_amount=Decimal(str(pending['total'])),
                coupon=coupon,
                payment_status='paid',
            )

            for item in normalized_items:
                variant = locked_variants[item['variant_id']]
                OrderItem.objects.create(
                    order=order,
                    variant=variant,
                    price=item['unit_price'],
                    quantity=item['quantity'],
                )
                variant.stock -= item['quantity']
                variant.save(update_fields=['stock'])

            Payment.objects.create(
                order=order,
                payment_method='razorpay',
                payment_status='success',
                razorpay_order_id=razorpay_order_id,
                razorpay_payment_id=razorpay_payment_id,
                razorpay_signature=razorpay_signature,
                amount=Decimal(str(pending['total'])),
            )
            if coupon:
                CouponUsage.objects.get_or_create(
                    user=request.user, coupon=coupon, order=order,
                    defaults={'is_used': True, 'is_refunded': False}
                )
                Coupon.objects.filter(pk=coupon.pk).update(
                    used_count=F('used_count') + 1
                )

            matched_cart_item_ids = []
            for item in normalized_items:
                cart_item = (
                    CartItem.objects
                    .select_for_update()
                    .filter(id=item['cart_item_id'], cart=cart, variant_id=item['variant_id'])
                    .first()
                )
                if cart_item and cart_item.quantity == item['quantity']:
                    matched_cart_item_ids.append(cart_item.id)
            if matched_cart_item_ids:
                CartItem.objects.filter(cart=cart, id__in=matched_cart_item_ids).delete()

            def _clear_pending_session():
                request.session.pop('pending_razorpay', None)
                request.session.pop('coupon_id', None)

            transaction.on_commit(_clear_pending_session)

    except Exception:
        logger.exception(
            "Razorpay order creation failed after verification. order_id=%s payment_id=%s user_id=%s",
            razorpay_order_id,
            razorpay_payment_id,
            request.user.id,
        )
        messages.error(request, "Something went wrong while saving your order. Please contact support.")
        return redirect('payment_failed')

    messages.success(request, "Payment successful! Your order is confirmed.")
    return redirect('order_success', order_id=order.id)


@login_required
def payment_failed(request):
    # Pending checkout session is kept for retry unless fulfillment commits or
    # server-side failure confirmation explicitly clears it.
    return render(request, "user/payment_failed.html")
