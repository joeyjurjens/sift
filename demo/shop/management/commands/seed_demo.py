import datetime as dt
import io
import random
from decimal import Decimal

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from django_sift import configuration
from django_sift.configuration import changes
from django_sift.contrib.analytics.models import DocumentPopularity, SearchResultDay
from django_sift.forms.managed import managed_form
from django_sift.models import FieldConfig, SearchProfile, StopwordList, SynonymRule
from django_sift.suggestions import Line, Show
from django_sift.suggestions.definition import SuggestionsEntry
from python_sift.query.profiles import MAIN
from python_sift.text.normalizers import Normalizer, Remove
from shop import forms as shop_forms
from shop.models import Brand, Category, Product, Tag
from shop.sift import ProductIndex

BRANDS = [
    "Northwind",
    "Kestrel",
    "Juniper & Co",
    "Atlas",
    "Lumen",
    "Fjord",
    "Copperline",
    "Halcyon",
]
CATEGORIES = {
    "Kitchen": [
        "kettle",
        "chef's knife",
        "cast iron pan",
        "coffee grinder",
        "cutting board",
    ],
    "Outdoor": ["tent", "hiking boots", "rain jacket", "camping stove", "sleeping bag"],
    "Home": [
        "desk lamp",
        "wool blanket",
        "ceramic vase",
        "linen curtains",
        "reading chair",
    ],
    "Audio": ["headphones", "bookshelf speaker", "turntable", "soundbar", "earbuds"],
    "Garden": [
        "watering can",
        "pruning shears",
        "raised bed",
        "garden hose",
        "seed tray",
    ],
    "Electrical": [
        "lever connector",
        "splicing connector",
        "push-in connector",
        "junction box",
        "terminal block",
    ],
}
# Electrical parts are WAGO's, with part numbers written as makers and
# shops do: with a dash, a slash, the brand in front.
ELECTRICAL_BRAND = "WAGO"
WAGO_PARTS = [
    "221-2411",
    "221-2401",
    "221-2431",
    "221-412",
    "221-413",
    "221-415",
    "WAGO 221/413",
    "221-612",
    "221-615",
    "2273-202",
    "2273-203",
    "2273-204",
    "2273-205",
    "2273-208",
    "773-602",
    "773-604",
    "773-606",
    "2006-1201",
    "2002-1401",
    "280-901",
]
SERIES = ["222", "2273", "773", "2002", "2006", "280", "750"]
"""More of the maker's series, for the electrical parts after those above."""
ADJECTIVES = [
    "Classic",
    "Compact",
    "Heavy-duty",
    "Minimal",
    "Vintage",
    "Pro",
    "Lightweight",
    "Smart",
]
MATERIALS = [
    "oak",
    "steel",
    "linen",
    "copper",
    "bamboo",
    "leather",
    "recycled",
    "stoneware",
]
TAGS = [
    "eco",
    "gift idea",
    "bestseller",
    "new",
    "handmade",
    "sale",
    "limited",
    "premium",
    "travel",
]
# The Dutch shop's words: each item with whether it's a "het" word (an
# adjective before it takes no -e), adjectives as (before "de", before
# "het"), materials as (an adjective, a noun).
DUTCH_ITEMS = {
    "kettle": ("waterkoker", False),
    "chef's knife": ("koksmes", True),
    "cast iron pan": ("gietijzeren pan", False),
    "coffee grinder": ("koffiemolen", False),
    "cutting board": ("snijplank", False),
    "tent": ("tent", False),
    "hiking boots": ("wandelschoenen", False),
    "rain jacket": ("regenjas", False),
    "camping stove": ("kampeerbrander", False),
    "sleeping bag": ("slaapzak", False),
    "desk lamp": ("bureaulamp", False),
    "wool blanket": ("wollen deken", False),
    "ceramic vase": ("keramische vaas", False),
    "linen curtains": ("linnen gordijnen", False),
    "reading chair": ("leesstoel", False),
    "headphones": ("koptelefoon", False),
    "bookshelf speaker": ("boekenplankspeaker", False),
    "turntable": ("platenspeler", False),
    "soundbar": ("soundbar", False),
    "earbuds": ("oordopjes", False),
    "watering can": ("gieter", False),
    "pruning shears": ("snoeischaar", False),
    "raised bed": ("moestuinbak", False),
    "garden hose": ("tuinslang", False),
    "seed tray": ("zaaibak", False),
    "lever connector": ("hendelklem", False),
    "splicing connector": ("verbindingsklem", False),
    "push-in connector": ("steekklem", False),
    "junction box": ("lasdoos", False),
    "terminal block": ("klemmenblok", True),
}
DUTCH_ADJECTIVES = {
    "Classic": ("Klassieke", "Klassiek"),
    "Compact": ("Compacte", "Compact"),
    "Heavy-duty": ("Robuuste", "Robuust"),
    "Minimal": ("Minimalistische", "Minimalistisch"),
    "Vintage": ("Vintage", "Vintage"),
    "Pro": ("Pro", "Pro"),
    "Lightweight": ("Lichte", "Licht"),
    "Smart": ("Slimme", "Slim"),
}
DUTCH_MATERIALS = {
    "oak": ("eiken", "eikenhout"),
    "steel": ("stalen", "staal"),
    "linen": ("linnen", "linnen"),
    "copper": ("koperen", "koper"),
    "bamboo": ("bamboe", "bamboe"),
    "leather": ("leren", "leer"),
    "recycled": ("gerecyclede", "gerecycled materiaal"),
    "stoneware": ("stenen", "steengoed"),
}
DUTCH_CATEGORIES = {
    "Kitchen": "keuken",
    "Outdoor": "buitensport",
    "Home": "wonen",
    "Audio": "audio",
    "Garden": "tuin",
    "Electrical": "elektra",
}
COLORS = ["black", "white", "green", "red", "blue", "natural"]
SPECS = {
    "Kitchen": lambda rng: {
        "capacity_l": rng.choice([0.5, 1, 1.5, 1.7]),
        "dishwasher_safe": rng.choice([True, False]),
    },
    "Outdoor": lambda rng: {
        "weight_g": rng.randrange(300, 4000, 50),
        "waterproof": rng.choice(["yes", "no"]),
    },
    "Home": lambda rng: {
        "wattage": rng.choice([4, 6, 9, 12]),
        "dimensions": rng.choice(["small", "medium", "large"]),
    },
    "Audio": lambda rng: {
        "wireless": rng.choice([True, False]),
        "battery_hours": rng.choice([8, 20, 30, 40]),
    },
    "Garden": lambda rng: {
        "length_m": rng.choice([10, 15, 25]),
        "frost_proof": rng.choice([True, False]),
    },
    "Electrical": lambda rng: {
        "poles": rng.choice([2, 3, 4, 5, 8]),
        "max_current_a": rng.choice([24, 32, 41]),
    },
}
CITIES = [
    (52.37, 4.90),
    (51.92, 4.48),
    (52.09, 5.12),
    (51.44, 5.47),
    (53.22, 6.57),
    None,
]


def in_dutch(adjective, material, item, category, number):
    """A product's Dutch name and description, from its English words."""
    noun, neuter = DUTCH_ITEMS[item]
    before_de, before_het = DUTCH_ADJECTIVES[adjective]
    material_adjective, material_noun = DUTCH_MATERIALS[material]
    name = f"{before_het if neuter else before_de} {material_adjective} {noun}"
    description = (
        f"Een {(before_het if neuter else before_de).lower()} {noun} van "
        f"{material_noun}. Nummer {number} in ons {DUTCH_CATEGORIES[category]}"
        "assortiment."
    )
    return name, description


PICTURE_COLOURS = {
    "Kitchen": ("#fde68a", "#92400e"),
    "Outdoor": ("#a7f3d0", "#065f46"),
    "Home": ("#c7d2fe", "#3730a3"),
    "Audio": ("#fecaca", "#991b1b"),
    "Garden": ("#d9f99d", "#3f6212"),
    "Electrical": ("#e5e7eb", "#1f2937"),
}


def picture(category, item):
    """A made-up product picture: the item's initials on its category's
    colour, saved once in the media storage. Returns its name there."""
    from PIL import Image, ImageDraw, ImageFont

    name = f"products/{item.replace(' ', '-').replace(chr(39), '')}.png"
    if default_storage.exists(name):
        return name
    background, ink = PICTURE_COLOURS[category]
    image = Image.new("RGB", (192, 192), background)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((24, 24, 168, 168), radius=28, outline=ink, width=6)
    initials = "".join(word[0] for word in item.split()[:2]).upper()
    font = ImageFont.load_default(size=72)
    draw.text((96, 96), initials, fill=ink, font=font, anchor="mm")
    data = io.BytesIO()
    image.save(data, "PNG")
    return default_storage.save(name, ContentFile(data.getvalue()))


POPULAR = 60
"""How many products have been clicked and bought."""


def results_clicked(products, today):
    """Six weeks of made-up clicks and purchases: a few favourites, a long
    tail, and one product that was popular a month ago but isn't now."""
    rng = random.Random(11)
    rows = []
    for rank, product in enumerate(rng.sample(products, POPULAR), 1):
        faded = rank == 3
        for back in range(42):
            if faded and back < 25:
                continue
            clicks = round(rng.gauss(24 / rank**0.8, 1.2))
            if clicks < 1:
                continue
            bought = sum(rng.random() < 0.06 for _ in range(clicks))
            in_basket = bought + sum(rng.random() < 0.08 for _ in range(clicks))
            # A click says 1 to 3, by its position in the results; "add to
            # cart" comes from the browser, a purchase from the shop itself.
            for kind, count, weight in (
                ("", clicks, 1.5),
                ("add_to_cart", in_basket, 0.2),
                ("purchase", bought, 1.0),
            ):
                if count:
                    rows.append(
                        SearchResultDay(
                            index_name=ProductIndex._meta.name,
                            document_id=str(product.pk),
                            day=today - dt.timedelta(days=back),
                            kind=kind,
                            count=count,
                            weight=count * weight,
                        )
                    )
    return rows


def ean13(rng):
    """A made-up EAN-13 barcode with a valid check digit."""
    digits = [8, 7] + [rng.randrange(10) for _ in range(10)]
    total = sum(d * (3 if i % 2 else 1) for i, d in enumerate(digits))
    return "".join(map(str, digits)) + str((10 - total % 10) % 10)


class Command(BaseCommand):
    help = "Create the demo shop and journal and index them (deterministic; safe to rerun)."

    def add_arguments(self, parser):
        parser.add_argument("--count", type=int, default=400)

    def handle(self, *args, count, **options):
        self.configure_search()
        self.seed(count)
        # The Wagtail journal next to the shop, so one command seeds the demo.
        call_command("seed_journal")

    @transaction.atomic
    def seed(self, count):
        rng = random.Random(42)
        Product.objects.all().delete()
        brands = [Brand.objects.get_or_create(name=name)[0] for name in BRANDS]
        wago = Brand.objects.get_or_create(name=ELECTRICAL_BRAND)[0]
        parts = iter(WAGO_PARTS)
        tags = [Tag.objects.get_or_create(name=name)[0] for name in TAGS]
        products = []
        for number in range(count):
            category_name = rng.choice(list(CATEGORIES))
            item = rng.choice(CATEGORIES[category_name])
            adjective, material = rng.choice(ADJECTIVES), rng.choice(MATERIALS)
            city = rng.choice(CITIES)
            electrical = category_name == "Electrical"
            brand = wago if electrical else rng.choice(brands)
            part_number = (
                (next(parts, "") or f"{rng.choice(SERIES)}-{rng.randrange(100, 999)}")
                if electrical
                else f"{brand.name[:2].upper()}-{number:05d}"
            )
            name_nl, description_nl = in_dutch(
                adjective, material, item, category_name, number
            )
            products.append(
                Product(
                    name=f"{adjective} {material} {item}",
                    description=(
                        f"A {adjective.lower()} {item} made of {material}. "
                        f"Number {number} in our {category_name.lower()} range."
                    ),
                    name_nl=name_nl,
                    description_nl=description_nl,
                    brand=brand,
                    part_number=part_number,
                    ean=ean13(rng),
                    category=Category.objects.get_or_create(name=category_name)[0],
                    image=picture(category_name, item),
                    price=Decimal(rng.randrange(500, 50000)) / 100,
                    rating=round(rng.uniform(2.5, 5), 1)
                    if rng.random() > 0.1
                    else None,
                    stock=rng.choice([0, 0, 3, 12, 40]),
                    released=dt.date(2024, 1, 1)
                    + dt.timedelta(days=rng.randrange(0, 1000)),
                    latitude=city[0] if city else None,
                    longitude=city[1] if city else None,
                    specs={
                        "color": rng.choice(COLORS),
                        "material": material,
                        **SPECS[category_name](rng),
                    },
                )
            )
        # bulk_create sends no signals, so indexing happens explicitly below.
        Product.objects.bulk_create(products)
        for product in Product.objects.all():
            product.tags.set(rng.sample(tags, rng.randrange(0, 4)))
        # The products are new, so what was clicked before is gone.
        for model in (SearchResultDay, DocumentPopularity):
            model.objects.filter(index_name=ProductIndex._meta.name).delete()
        SearchResultDay.objects.bulk_create(
            results_clicked(list(Product.objects.order_by("pk")), timezone.localdate())
        )
        transaction.on_commit(self.index)
        self.stdout.write(f"Created {count} products.")

    def configure_search(self):
        """How searches match part numbers, barcodes and brands, set up as an
        admin does it in the search console (the same configuration
        changes), not in the index's code."""
        name = ProductIndex._meta.name
        FieldConfig.objects.filter(
            index_name=name, name__in=["part_number_match", "ean_match", "brand_words"]
        ).delete()
        SearchProfile.objects.filter(index_name=name, key=MAIN).delete()
        SynonymRule.objects.filter(index_name=name).delete()
        StopwordList.objects.filter(index_name=name).delete()
        configuration.loader.invalidate()
        # Fields → Part number → Match however it's typed: capitals, dashes,
        # slashes, dots and spaces don't matter, so "221-2411", "221 2411"
        # and "2212411" are one value; the start of it finds codes as typed.
        changes.add_variant(
            ProductIndex,
            "part_number",
            "whole",
            normalizer=Normalizer(
                "lowercase", "asciifolding", Remove(" -/."), "trim", "collapse_spaces"
            ),
        )
        # Barcodes are typed with spaces at times.
        changes.add_variant(
            ProductIndex, "ean", "whole", normalizer=Normalizer(Remove(" -"))
        )
        # The brand's words, searched like text.
        changes.add_variant(ProductIndex, "brand", "words")
        configuration.loader.invalidate()
        # Relevance → Field weights.
        changes.save_profile(
            ProductIndex,
            MAIN,
            [
                changes.ProfileEntry("name", 3.0, "words"),
                changes.ProfileEntry("description", 1.0, "words"),
                changes.ProfileEntry("brand_words", 2.0, "words"),
                changes.ProfileEntry("part_number_match", 10.0, "prefix"),
                changes.ProfileEntry("ean_match", 10.0, "words"),
            ],
        )
        # Relevance → Synonyms: a brand people misspell. Engines that forgive
        # typos can match "Despite typos" instead.
        SynonymRule.objects.create(index_name=name, rule="wagoo => wago")
        # Words that mean the same in one language only: the Dutch shop's
        # visitors say "fluitketel" and "waterkoker" for the same thing.
        SynonymRule.objects.create(
            index_name=name, language="nl", rule="waterkoker, fluitketel"
        )
        SynonymRule.objects.create(
            index_name=name, language="en", rule="headphones, headset"
        )
        # Relevance → Ignored words, per language.
        StopwordList.objects.create(
            index_name=name, language="nl", words="de, het, een, voor, met"
        )
        StopwordList.objects.create(
            index_name=name, language="en", words="the, a, for, with"
        )
        configuration.loader.invalidate()
        # Search pages → Shop search → Search suggestions: products with
        # their picture, name, brand and price under the search box.
        page = managed_form(ProductIndex, shop_forms.ProductSearchForm.Meta.key)
        assert page is not None
        changes.save_suggestions(
            page,
            SuggestionsEntry(
                items=6,
                lines=(
                    Line("image", Show.IMAGE, size=48),
                    Line("name", Show.TITLE),
                    Line("brand", Show.TEXT),
                    Line("price", Show.PRICE, currency="€"),
                ),
            ),
        )
        configuration.loader.invalidate()

    def index(self):
        # As `manage.py sift rebuild`: the console then knows the documents
        # match the configuration above.
        call_command("sift", "rebuild", "--index", ProductIndex._meta.name, verbosity=0)
        # As the daily `manage.py prune_search_analytics` does.
        call_command("sift", "popularity", "--index", ProductIndex._meta.name)
        self.stdout.write(f"Indexed {ProductIndex.search().execute().total} products.")
