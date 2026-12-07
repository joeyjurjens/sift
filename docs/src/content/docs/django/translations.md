---
title: Translations, catalogs and dimensions
description: Translated model fields, the translation sources django-sift picks, and customer catalogs and per-customer values in Django views.
---

This page covers what django-sift adds to [languages](../guides/languages.md) and [customer data](../guides/customer-data.md): translated model fields, the translation sources it picks for you, and applying catalogs and dimensions in views.

## Translated model fields

django-sift finds the translated attributes of your models through the translation source, so indexes don't need to name languages:

```python title="catalogue/sift.py"
import django_sift as sift

from .models import Product


@sift.register
class ProductIndex(sift.ModelIndex):
    title = sift.TextField()  # translated in the model: stored per language
    category = sift.KeywordField(filterable=True, facetable=True)  # likewise
    sku = sift.KeywordField(filterable=True)  # not translated: stored once
    slogan = sift.TextField(translate=True)
    internal_note = sift.TextField(translate=False)

    class Meta:
        model = Product
```

```python
# A Dutch visitor on /nl/zoeken/?q=ketel, with LocaleMiddleware
results = ProductIndex.search("ketel").execute()
results.hits[0].doc.title  # 'Koperen ketel'

ProductIndex.search("kessel").language("de")  # another language, explicitly
```

A search uses the active language, which in Django is the request's language from `LocaleMiddleware`. Django search forms show each translated facet in the visitor's language. The search console lists each language's field, such as `title_nl`, so you can tune each one separately.

## Where languages come from

django-sift picks a [translation source](../guides/languages.md#where-languages-come-from-translation-sources) for you, in this order:

1. A source that an installed package registered with `python_sift.schema.translations.register()`.
2. The class named in the `SEARCH_TRANSLATIONS` setting, such as `"path.to.Source"`.
3. Adapters for installed packages: django-modeltranslation, django-parler, and Wagtail when `django_sift_wagtail` is installed. If several are installed, they are combined.
4. `LANGUAGES` from your settings, with a column per language (`title_nl`), for fields marked `translate=True`.

You can write a source of your own as described in [Writing a source](../guides/languages.md#writing-a-source). Register it in an `AppConfig.ready()` method:

```python title="catalogue/apps.py"
from django.apps import AppConfig


class CatalogueConfig(AppConfig):
    name = "catalogue"

    def ready(self):
        from python_sift.schema import translations

        from catalogue.translations import ColumnPerLanguage

        translations.register(ColumnPerLanguage())
```

Or point the [`SEARCH_TRANSLATIONS`](../reference/django/settings.md#search_translations) setting at the class. Every index of a model that the source translates is then translated, without changes to the index.

Wagtail's locales are covered in [Using sift's API with Wagtail](../wagtail/sift-api.md#locales).

## Catalogs in Django

Add the [catalog filter](../guides/customer-data.md#customer-catalogs) in `get_base_search()` of every view a customer searches with. A mixin keeps this in one place:

```python title="catalogue/views.py"
import django_sift as sift
from django_sift.views import SearchView

from .sift import ProductIndex


class CustomerCatalog:
    """Mix into every view a customer searches with."""

    def get_base_search(self):
        return (
            super()
            .get_base_search()
            .filter(
                sift.visible_to(
                    ProductIndex.selections, customer_selections(self.request)
                )
            )
        )


class ProductSearch(CustomerCatalog, SearchView):
    form_class = ProductSearchForm
```

`customer_selections(request)` is your own function. Use the mixin on every endpoint that searches the index, including the search page, its JSON view, the autocomplete view and Django REST Framework views. See [Security in Django](security.md#scope-searches-per-user).

For an [index per customer](../guides/customer-data.md#an-index-per-customer), pick the partition in `get_base_search()`:

```python
class OwnCatalog:
    def get_base_search(self):
        return super().get_base_search().partition(self.request.user.company.code)
```


## Dimensions in Django

In Django, the app that holds the values registers the source in its `AppConfig.ready()`. The source's [`varying_fields()`](../guides/customer-data.md#describing-the-dimension) names the model attributes that vary, so model indexes pick them up without `per=`:

```python title="pricing/search.py"
from catalogue.models import Product
from pricing.models import CustomerGroup


class GroupPrices:
    def keys(self):
        return list(CustomerGroup.objects.values_list("code", flat=True))

    def default_key(self):
        return "retail"

    def varying_fields(self, cls):
        return ("price",) if issubclass(cls, Product) else ()

    def value(self, product, name, key):
        found = next(
            (p for p in product.group_prices.all() if p.group.code == key), None
        )
        return found.amount if found else None
```

```python title="pricing/apps.py"
from django.apps import AppConfig


class PricingConfig(AppConfig):
    name = "pricing"

    def ready(self):
        from python_sift.schema import dimensions

        from pricing.search import GroupPrices

        dimensions.register("customer_group", GroupPrices())
```

The index doesn't mention customer groups. Prefetch the data `value()` reads in `get_queryset()`:

```python title="catalogue/sift.py"
import django_sift as sift

from .models import Product


@sift.register
class ProductIndex(sift.ModelIndex):
    name = sift.TextField()
    price = sift.DecimalField(filterable=True, sortable=True)  # varies per group

    class Meta:
        model = Product

    @classmethod
    def get_queryset(cls):
        return Product.objects.prefetch_related("group_prices__group")
```

Pick the customer's key in your views:

```python
class CustomerPrices:
    def get_base_search(self):
        group = getattr(self.request.user, "customer_group", None)
        return (
            super()
            .get_base_search()
            .for_keys(customer_group=group.code if group else "retail")
        )
```

## See also

- [Languages](../guides/languages.md)
- [Customer catalogs and per-customer values](../guides/customer-data.md)
- [Security in Django](security.md)
