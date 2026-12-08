from django.db import models


class Brand(models.Model):
    name = models.CharField(max_length=100, unique=True)

    def __str__(self) -> str:
        return self.name


class Category(models.Model):
    name = models.CharField(max_length=100, unique=True)

    class Meta:
        verbose_name_plural = "categories"

    def __str__(self) -> str:
        return self.name


class Tag(models.Model):
    name = models.CharField(max_length=50, unique=True)

    def __str__(self) -> str:
        return self.name


class Product(models.Model):
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    # The Dutch shop's texts; empty shows the English ones.
    name_nl = models.CharField("name (Dutch)", max_length=200, blank=True)
    description_nl = models.TextField("description (Dutch)", blank=True)
    brand = models.ForeignKey(Brand, on_delete=models.PROTECT)
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    tags = models.ManyToManyField(Tag, blank=True)
    part_number = models.CharField(
        max_length=40,
        blank=True,
        help_text="The manufacturer's part number as printed, e.g. “221-2411”.",
    )
    ean = models.CharField(
        "EAN", max_length=13, blank=True, help_text="The 13-digit barcode."
    )
    image = models.ImageField(
        upload_to="products/",
        blank=True,
        help_text="A picture of the product, shown in the search box's suggestions.",
    )
    price = models.DecimalField(max_digits=8, decimal_places=2)
    rating = models.FloatField(null=True, blank=True)
    stock = models.PositiveIntegerField(default=0)
    released = models.DateField()
    published = models.BooleanField(
        default=True, help_text="Unpublished products leave the search index."
    )
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    specs = models.JSONField(
        default=dict,
        blank=True,
        help_text="Free-form specifications per product (color, material, wattage).",
    )

    def __str__(self) -> str:
        return self.name
