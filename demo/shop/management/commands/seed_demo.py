import datetime as dt
import random
from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import transaction

from shop.models import Brand, Category, Product, Tag
from shop.sift import ProductIndex
from sift import indexing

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
}
CITIES = [
    (52.37, 4.90),
    (51.92, 4.48),
    (52.09, 5.12),
    (51.44, 5.47),
    (53.22, 6.57),
    None,
]


class Command(BaseCommand):
    help = "Create the demo shop and journal and index them (deterministic; safe to rerun)."

    def add_arguments(self, parser):
        parser.add_argument("--count", type=int, default=400)

    def handle(self, *args, count, **options):
        # Storage first: the saves below are indexed as they commit.
        indexing.setup(ProductIndex)
        self.seed(count)
        # The Wagtail journal next to the shop, so one command seeds the demo.
        call_command("seed_journal")

    @transaction.atomic
    def seed(self, count):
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
        transaction.on_commit(self.index)
        self.stdout.write(f"Created {count} products.")

    def index(self):
        indexing.rebuild(ProductIndex)
        self.stdout.write(f"Indexed {ProductIndex.search().execute().total} products.")
