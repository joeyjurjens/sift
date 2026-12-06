from django.db import models


class Author(models.Model):
    name = models.CharField(max_length=100)

    def __str__(self) -> str:
        return self.name


class Topic(models.Model):
    name = models.CharField(max_length=100)

    def __str__(self) -> str:
        return self.name


class Article(models.Model):
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    category = models.CharField(max_length=50)
    tags = models.CharField(max_length=200, blank=True)
    views = models.PositiveIntegerField(default=0)
    published = models.BooleanField(default=True)
    author = models.ForeignKey(Author, null=True, blank=True, on_delete=models.SET_NULL)
    topics = models.ManyToManyField(Topic, blank=True)

    def __str__(self) -> str:
        return self.title


class Amenity(models.Model):
    name = models.CharField(max_length=100)


class Listing(models.Model):
    """A rental whose amenities go through a model of the project's own."""

    title = models.CharField(max_length=200)
    amenities = models.ManyToManyField(Amenity, through="ListingAmenity", blank=True)


class ListingAmenity(models.Model):
    listing = models.ForeignKey(Listing, on_delete=models.CASCADE)
    amenity = models.ForeignKey(Amenity, on_delete=models.CASCADE)
