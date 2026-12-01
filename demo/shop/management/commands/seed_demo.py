import datetime as dt
import random
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from django_sift.core import indexing
from shop.models import Brand, Category, Product, Tag
from shop.search import ProductIndex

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
}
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
CITIES = [
    (52.37, 4.90),
    (51.92, 4.48),
    (52.09, 5.12),
    (51.44, 5.47),
    (53.22, 6.57),
    None,
]


class Command(BaseCommand):
    help = "Create demo products and index them (deterministic; safe to rerun)."

    def add_arguments(self, parser):
        parser.add_argument("--count", type=int, default=400)

    @transaction.atomic
    def handle(self, *args, count, **options):
        rng = random.Random(42)
        Product.objects.all().delete()
        brands = [Brand.objects.get_or_create(name=name)[0] for name in BRANDS]
        tags = [Tag.objects.get_or_create(name=name)[0] for name in TAGS]
        products = []
        for number in range(count):
            category_name = rng.choice(list(CATEGORIES))
            item = rng.choice(CATEGORIES[category_name])
            adjective, material = rng.choice(ADJECTIVES), rng.choice(MATERIALS)
            city = rng.choice(CITIES)
            products.append(
                Product(
                    name=f"{adjective} {material} {item}",
                    description=(
                        f"A {adjective.lower()} {item} made of {material}. "
                        f"Number {number} in our {category_name.lower()} range."
                    ),
                    brand=rng.choice(brands),
                    category=Category.objects.get_or_create(name=category_name)[0],
                    price=Decimal(rng.randrange(500, 50000)) / 100,
                    rating=round(rng.uniform(2.5, 5), 1)
                    if rng.random() > 0.1
                    else None,
                    stock=rng.choice([0, 0, 3, 12, 40]),
                    released=dt.date(2024, 1, 1)
                    + dt.timedelta(days=rng.randrange(0, 1000)),
                    latitude=city[0] if city else None,
                    longitude=city[1] if city else None,
                )
            )
        # bulk_create sends no signals, so indexing happens explicitly below.
        Product.objects.bulk_create(products)
        for product in Product.objects.all():
            product.tags.set(rng.sample(tags, rng.randrange(0, 4)))
        transaction.on_commit(self.index)
        self.stdout.write(f"Created {count} products.")

    def index(self):
        indexing.rebuild(ProductIndex)
        self.stdout.write(f"Indexed {ProductIndex.search().execute().total} products.")
