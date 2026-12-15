"""Exact Material Exchange prices for localized labels and machine data."""

# Django
from django import template
from django.utils.formats import number_format

from ..utils.material_exchange_pricing import exchange_price_text

register = template.Library()
register.filter("exchange_price_text", exchange_price_text)


@register.filter
def exchange_price(price):
    return number_format(exchange_price_text(price), force_grouping=True)
