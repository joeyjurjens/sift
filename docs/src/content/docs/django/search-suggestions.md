---
title: Search suggestions
description: Show suggested searches and items, with pictures and prices, in a dropdown under a search box, set up in the search console or in code.
---

While visitors type in a search box, a list can drop down under it with suggestions. It can start with searches, such as "winter coat" for "win", and then show items that match what was typed so far, such as products or articles. Each item shows the fields you choose: a title, smaller lines of text, a picture and a price.

This page covers setting the list up in the search console, the same in code, how the list is served and drawn, and how pictures are made small.

## Setting it up in the search console

Each search page has its own suggestions. In the search console, open **Search pages**, choose a page and open its **Search suggestions** tab.

Under **What the list offers** you choose:

- **Suggest searches**: whether the list starts with searches, and how many. These are the searches you add under **Insights**, and, with the [analytics app](analytics.md), popular searches that found something.
- **Suggest items**: whether the list shows matching items, and how many.

Under **How each item looks** you build the item from lines. Each line shows one field, in one of these ways:

| Shown as | What visitors see |
|---|---|
| Title | Larger text, with the letters the visitor typed marked |
| Text | A smaller line under the title, such as the brand |
| Picture | The field's image, made small, at the start of the item |
| Price | A number as an amount of money, at the end of the item. You choose what goes before it, such as `€`. |

Pictures always go first and prices last. The other lines show in the order you give them. Drag a line, or use its arrows, to move it. A text line can show the field's name before its value, as in "Brand: Acme".

The preview beside the form shows the list as visitors get it, with your changes before you save them. Type in its box to try other text. Changes apply as soon as you save, without a rebuild. **Back to the default** removes your changes, so the page's code decides again.

The **Search preview** shows the same list under its search box while you type, for the page chosen there.

Changing suggestions needs the add, change and delete permissions of *search suggestions* and *suggestion lines*.

## Setting it up in code

A search form says what its suggestions show in `Meta.suggestions`. This is the default; changes made in the console apply on top of it, setting by setting.

```python title="shop/forms.py"
from django.urls import reverse_lazy

from django_sift.forms import QueryField, SearchForm
from django_sift.suggestions import Line, Show, Suggestions

from .sift import ProductIndex


class ProductSearchForm(SearchForm):
    q = QueryField(autocomplete_url=reverse_lazy("product-suggestions"))

    class Meta:
        index = ProductIndex
        manageable = True
        key = "shop.products"
        suggestions = Suggestions(
            searches=3,
            items=6,
            lines=(
                Line(ProductIndex.image, Show.IMAGE, size=48),
                Line(ProductIndex.name, Show.TITLE),
                Line(ProductIndex.brand, Show.TEXT),
                Line(ProductIndex.price, Show.PRICE, currency="€"),
            ),
        )
```

`Suggestions` takes:

| Option | Default | Meaning |
|---|---|---|
| `searches` | `5` | The most searches to suggest. `0` leaves them out. |
| `items` | `5` | The most items to suggest. `0` leaves them out. |
| `lines` | `()` | The lines of each item. Without lines, an item is its title: the index's first `autocomplete=True` text field. |

`Line(field, show=Show.TEXT, *, labelled=False, size=48, currency="")` takes a field or its name. `labelled` puts the field's name before the value. `size` is a picture's width and height in CSS pixels: 32, 48 or 64. `currency` goes before a price.

Without `Meta.suggestions`, a form suggests 5 searches and 5 items by their title. Forms that aren't [manageable](search-pages.md#let-admins-adjust-a-form) use their code as it is.

## The view

`AutocompleteView` serves the list for a form. Point the search box at it with `QueryField(autocomplete_url=...)`.

```python title="shop/views.py"
from django_sift.views import AutocompleteView


class ProductSuggestions(AutocompleteView):
    form_class = ProductSearchForm
```

```python title="shop/urls.py"
urlpatterns = [
    path("suggestions/", ProductSuggestions.as_view(), name="product-suggestions"),
]
```

Without a `form_class`, set `index`, and the view uses the index's default form. Items are found with [`sift.Autocomplete`](../guides/autocomplete.md#searching-as-you-type): every word must match, the last one as the start of a word.

A request that prefers HTML, as `autocomplete()` sends in `"html"` mode, gets the list rendered from a template. Any other request gets JSON. Both have a `Vary: Accept` header.

| Attribute | Default | Meaning |
|---|---|---|
| `form_class` | `None` | The form whose suggestions to show |
| `index` | `None` | Without a `form_class`, the index whose default form to use |
| `template_name` | `"sift/suggestions/dropdown.html"` | The template for HTML answers |
| `min_length` | `2` | Shorter text gets an empty list |
| `max_length` | `100` | Longer text gets a 400 response |
| `query_param` | `"q"` | The query parameter |
| `searches_timeout` | `60` | Seconds the suggested searches for a start are cached |
| `using` | `None` | The backend alias to search |

These methods are the places to change what the view does:

| Method | Does |
|---|---|
| `get_base_search()` | The search items come from. Scope it per user here, as on the search page. See [Security](security.md#scope-searches-per-user). |
| `get_suggestions()` | What the list shows: the form's code with the console's changes |
| `get_item_url(hit)` | Where choosing an item goes. Return `""`, the default, to search for its title instead. |
| `get_dropdown(text, suggestions, searches, results)` | The finished list, a `Dropdown`. Override it to add, remove or change suggestions, for example with `dataclasses.replace()`. |
| `render_dropdown(request, dropdown)` | The response |

`AsyncAutocompleteView` is the same view for async projects. It finds the searches and the items at the same time.

Requests count against the `autocomplete` [rate limit](security.md#rate-limiting).

## The HTML

The template is plain, semantic HTML: a listbox of options, in groups for the searches and the items.

```html
<div class="sift-suggestions" role="listbox" aria-label="Suggestions">
  <ul class="sift-suggestions__group sift-suggestions__group--searches" role="group" aria-label="Searches">
    <li class="sift-suggestions__heading" role="presentation" aria-hidden="true">Searches</li>
    <li class="sift-suggestion sift-suggestion--search" role="option" data-sift-value="cast iron pan">
      <span class="sift-suggestion__title"><mark>cast</mark> iron pan</span>
    </li>
  </ul>
  <ul class="sift-suggestions__group sift-suggestions__group--items" role="group" aria-label="Products">
    <li class="sift-suggestions__heading" role="presentation" aria-hidden="true">Products</li>
    <li class="sift-suggestion sift-suggestion--item" role="option" data-sift-value="Cast iron pan" data-sift-id="12">
      <img class="sift-suggestion__picture" src="/media/products/pan.png" width="48" height="48" alt="">
      <span class="sift-suggestion__body">
        <span class="sift-suggestion__title"><mark>Cast</mark> iron pan</span>
        <span class="sift-suggestion__text">Kestrel</span>
      </span>
      <data class="sift-suggestion__price" value="24.50">€ 24.50</data>
    </li>
  </ul>
</div>
```

The picture's `alt` is empty because the title next to it already names the item. An item without a picture, in a list with pictures, gets an empty `span.sift-suggestion__picture--none` in its place, so the titles line up.

These class names are stable, so a site can style them:

| Class | On |
|---|---|
| `sift-suggestions` | The list |
| `sift-suggestions__group`, `--searches`, `--items` | Each group |
| `sift-suggestions__heading` | A group's heading |
| `sift-suggestion`, `--search`, `--item` | Each option |
| `sift-suggestion__picture`, `--none` | A picture, or the place of a missing one |
| `sift-suggestion__body` | The title and text lines |
| `sift-suggestion__title`, `sift-suggestion__text` | A title or text line |
| `sift-suggestion__name` | A field's name before its value |
| `sift-suggestion__price` | A price |

Each line also has `data-sift-field` with its field's name.

### Styles

`django_sift/suggestions.css` is a small stylesheet for the list. It places the list under the search box, whose parent should have `position: relative`. Load it, replace it, or change its variables:

```html
<link rel="stylesheet" href="{% static 'django_sift/suggestions.css' %}">
<style>
  .sift-suggestions { --sift-suggestions-accent: #ecfdf5; }
</style>
```

The variables are `--sift-suggestions-background`, `--sift-suggestions-text`, `--sift-suggestions-muted`, `--sift-suggestions-border` and `--sift-suggestions-accent`, the colour of the active option.

### Overriding the templates

Override these templates in your project's `templates/` directory:

| Template | Draws | Context |
|---|---|---|
| `sift/suggestions/dropdown.html` | The list | `dropdown` |
| `sift/suggestions/search.html` | One suggested search | `dropdown`, `search` |
| `sift/suggestions/item.html` | One item | `dropdown`, `item` |

`dropdown` has `text` (what was typed), `searches`, `items`, `items_label` (what the items are, such as "Products", from the model's plural name) and `pictures` (the largest picture size). A search has `query` and `html`. An item has `id`, `label` (what choosing it searches for), `url`, `parts` (its lines), and the lines grouped as `pictures`, `texts` and `prices`. A line has `field`, `show`, `name`, `text`, `html` (safe HTML), `value` and, for pictures, `picture` with `url`, `width` and `height`.

Options need `role="option"` and `data-sift-value`, and `data-sift-url` where choosing them should open a page, for `autocomplete()` to work.

## In the browser

`autocomplete()` from [sift.js](sift-js.md#autocomplete) shows the list under a search box and handles the keyboard.

```html
<script type="module">
  import { autocomplete } from "{% static 'django_sift/sift.js' %}";
  autocomplete(document.querySelector("[data-autocomplete-url]"), { mode: "html" });
</script>
```

In `"html"` mode the view's template draws the list. In `"json"` mode the page draws it from the JSON. `renderSuggestions(data)` from sift.js draws the same markup as the template:

```js
autocomplete(input, {
  mode: "json",
  render(data) {
    // data.searches and data.items, as below.
    return renderSuggestions(data);
  },
});
```

The JSON looks like this:

```json
{
  "query": "cast ir",
  "searches": [{"query": "cast iron", "html": "<mark>cast ir</mark>on"}],
  "items_label": "Products",
  "items": [
    {
      "id": "12",
      "label": "Cast iron pan",
      "url": "",
      "lines": [
        {"field": "image", "show": "image", "name": "", "text": "", "html": "", "value": "products/pan.png",
         "picture": {"url": "/media/products/pan.png", "width": 48, "height": 48}},
        {"field": "name", "show": "title", "name": "", "text": "Cast iron pan",
         "html": "<mark>Cast</mark> <mark>ir</mark>on pan", "value": "Cast iron pan", "picture": null},
        {"field": "price", "show": "price", "name": "", "text": "€ 24.50", "html": "€ 24.50", "value": "24.50", "picture": null}
      ],
      "document": {"image": "products/pan.png", "name": "Cast iron pan", "price": "24.50"}
    }
  ]
}
```

`html` is safe HTML: the text escaped, with what was typed in `<mark>`. `document` holds the values of the lines' fields, and nothing else.

## Pictures

A document stores an image in whatever form fits where the image lives: an address, a file's name in Django's storage, a Wagtail image's id. A thumbnail adapter turns such values into the address of the image at a size. The adapter is chosen per field, and asked once for all the pictures of a list, so a list costs one query, not one per picture.

django-sift picks the first adapter that handles a field:

| Adapter | Handles | Gives |
|---|---|---|
| Wagtail images, with django-sift-wagtail | Fields whose model field is a foreign key to Wagtail's image model | A rendition that fills the size, made once and kept by Wagtail |
| Stored files | Fields whose model field is a `FileField` or an `ImageField` | The file as stored, through Django's default storage |
| Addresses | Every other field | The value itself, when it's an address (`https://…` or `/…`) |

The stored-files and address adapters give the image at its own size, and the stylesheet scales it into the square. A field of a `ModelIndex` reads its model field from its `source`:

```python title="shop/sift.py"
class ProductIndex(sift.ModelIndex):
    image = sift.KeywordField(null=True)  # the ImageField `image`

    def prepare_image(self, product):
        return product.image.name or None


class ArticleIndex(sift.ModelIndex):
    photo = sift.IntegerField(source="photo_id", null=True)  # a Wagtail image
```

### Your own adapter

An adapter has two methods. `handles(index, field)` says whether it makes the pictures of an index field. `urls(values, size)` returns the address of each value's image at `size` (with `width` and `height`), keyed by the value as text, and leaves out values it has no image for. Add it in an `AppConfig.ready()`; adapters added later are asked first.

This one uses [easy-thumbnails](https://github.com/SmileyChris/easy-thumbnails) for a model's `ImageField`:

```python title="shop/thumbnails.py"
from django.db import models
from easy_thumbnails.files import get_thumbnailer

from django_sift.thumbnails import model_field


class EasyThumbnails:
    def handles(self, index, field):
        return isinstance(model_field(index, field), models.ImageField)

    def urls(self, values, size):
        options = {"size": (size.width, size.height), "crop": True}
        return {
            str(name): get_thumbnailer(str(name)).get_thumbnail(options).url
            for name in values
        }
```

```python title="shop/apps.py"
class ShopConfig(AppConfig):
    name = "shop"

    def ready(self):
        from django_sift import thumbnails

        from .thumbnails import EasyThumbnails

        thumbnails.add_adapter(EasyThumbnails())
```

With [sorl-thumbnail](https://github.com/jazzband/sorl-thumbnail), `urls()` becomes:

```python
from sorl.thumbnail import get_thumbnail


def urls(self, values, size):
    geometry = f"{size.width}x{size.height}"
    return {
        str(name): get_thumbnail(str(name), geometry, crop="center").url
        for name in values
    }
```

## See also

- [Search pages](search-pages.md)
- [sift.js](sift-js.md)
- [The search console](search-console.md)
- [Analytics](analytics.md#suggested-searches)
- [Autocomplete](../guides/autocomplete.md)
