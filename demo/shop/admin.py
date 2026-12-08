from django.contrib import admin

from .models import Brand, Category, Product, Tag


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "brand",
        "category",
        "price",
        "rating",
        "stock",
        "published",
    ]
    list_filter = ["published", "category", "brand"]
    search_fields = ["name", "name_nl"]
    filter_horizontal = ["tags"]


admin.site.register([Brand, Category, Tag])
