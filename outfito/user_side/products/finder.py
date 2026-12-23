from admin_side.variants_management.models import Variant


def find_variants(
    *,
    product_type=None,
    color=None,
    size=None,
    product_keyword=None,
    price_above=None,
    price_under=None,
):
    variants = Variant.objects.filter(
        is_active=True,
        stock__gt=0,
        product__is_listed=True,
        product__is_deleted=False,
        product__category__is_active=True,
        product__category__is_deleted=False,
    ).select_related("product")

    if product_type:
        variants = variants.filter(product__product_type=product_type)

    if product_keyword:
        variants = variants.filter(product__name__icontains=product_keyword)

    if color:
        variants = variants.filter(color__iexact=color)

    if size:
        variants = variants.filter(size__iexact=size)

    if price_above is not None:
        variants = variants.filter(price__gt=price_above)

    if price_under is not None:
        variants = variants.filter(price__lt=price_under)

    return variants.order_by("price", "pk")