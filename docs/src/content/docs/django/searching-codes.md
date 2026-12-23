---
title: "Searching codes: SKUs, part numbers and barcodes"
description: Find records by codes typed with or without dashes, spaces and slashes, with an exact match first, set up in the search console or in code.
---

People type codes in many ways. One visitor types "221-2411", another "2212411" or "221 2411". This page shows how to make all of them find the same product, rank the product with that exact code first, and find codes from their first characters while someone is still typing. The same applies to SKUs, manufacturer part numbers, ISBNs, barcodes and reference numbers. You can set it up in the search console, without code, or in the index's code.

## How it works

A code is a keyword field: one value, not a list of words. Two things make codes easy to find.

The first is a normalizer. It cleans each value before it is stored, for example by making it lowercase and leaving out spaces, dashes, slashes and dots. "221-2411" is then stored as "2212411". Text that someone types into a search is cleaned the same way before it is compared, so "221 2411" also becomes "2212411".

The second is how a keyword field matches in a text search. It matches the whole cleaned text, not single words. With **Exact value**, "221-2411" finds the product whose code is "221-2411". With **Start of the value**, "221-24" also finds the codes that start with "22124". It doesn't find every product that has "24" somewhere in its description. A product whose code is equal to the text ranks above one whose code only starts with it.

The cleaned value is stored in a variant of the code field. The code field itself keeps the code as printed, so results and filters show "221-2411", not "2212411".

## In the search console

These steps set up matching for a part number field. They need permission to change fields and search profiles.

1. In **Fields**, open the code field, such as **Part number**. Under **Search box**, the row **Match however it's typed** has a **Set up** button. Click it.
2. The form for an extra way to match opens with **Match however it's typed** chosen. Under **Ignore when comparing**, keep **Yes** for **Capitals**, **Accents** and **Extra spaces**, and choose **Yes** for **These characters**. The characters to leave out start as a space, a dash, a slash and a dot. Change them if your codes use others.
3. Check the preview next to them. It shows the field's own values as they would be stored, such as "221-2411 → 2212411". Type a code in **Try what a visitor types**, such as "221 24", to see what it is compared as and which values it finds.
4. Leave **In the search box** on **Yes**. Under **Matches when visitors type**, pick **Start of the value** to find codes while they are being typed, or **Exact value** to find only complete codes. Barcodes are usually typed in full, so **Exact value** suits them.
5. Set the **Importance**. At ×10, a product with the typed code comes before products that only have the same numbers in their name or description.
6. Click **Add this way to match**. Its page opens. The index needs a rebuild before it has values, and the index's overview offers it.

It now shows under **Ranking and synonyms**, in **Field importance**, with its importance and its matching. You can change both there at any time, without a rebuild. On the code field's page, **Match however it's typed** now links to it. Changing what is ignored later is done on its page, under **What doesn't matter**, and needs a rebuild.

For a barcode, repeat the steps on the barcode field with only **These characters** on **Yes**, set to a space and a dash, and **Exact value**.

## In code

The same setup in code is a keyword variant with a normalizer, and a search profile that reads it:

```python title="shop/sift.py"
import django_sift as sift

from .models import Product


@sift.register
class ProductIndex(sift.ModelIndex):
    name = sift.TextField()
    brand = sift.KeywordField(source="brand.name", filterable=True, facetable=True)
    brand_words = sift.TextField(variant_of="brand")
    part_number = sift.KeywordField(filterable=True)
    part_number_match = sift.KeywordField(
        variant_of="part_number",
        searchable=True,
        normalizer=sift.Normalizer(
            "lowercase", sift.Remove(" -/."), "trim", "collapse_spaces"
        ),
    )
    ean = sift.KeywordField(filterable=True)
    ean_match = sift.KeywordField(
        variant_of="ean", searchable=True, normalizer=sift.Normalizer(sift.Remove(" -"))
    )

    main = sift.Profile(
        sift.Searched(name, 3),
        sift.Searched(brand_words, 2),
        sift.Searched(part_number_match, 10, match=sift.Matching.PREFIX),
        sift.Searched(ean_match, 10),
    )

    class Meta:
        model = Product
```

`sift.Remove(" -/.")` leaves out each of those characters. The other normalizer steps are described in [Keyword fields](../guides/fields.md#keyword-fields). `Matching.PREFIX` is **Start of the value**, and the default, `Matching.WORDS`, is **Exact value**.

Searches then find the code however it's typed:

```python
ProductIndex.search("221 2411").execute()  # the product with "221-2411" first
ProductIndex.search("221-24").execute()  # codes that start with 22124 first
```

A code whose matching is **Exact value** (`Matching.WORDS`) only matches complete codes, also in search boxes that match the last word typed as the start of a word.

Code and the console work together. Fields and variants added in the console come on top of the code's, and a search profile saved there replaces the code's profile of the same name. See [Configuration](../reference/configuration.md).

## Misspelled brands

A visitor who types "Wagoo" means the brand "WAGO". There are two ways to find it.

A synonym works on every engine. Under **Ranking and synonyms**, **Synonyms**, click **Only one way?** and enter "wagoo" as the search and "wago" as what it also finds. In code, it is the rule `wagoo => wago`. See [Synonyms](../guides/relevance.md#synonyms).

Matching despite typos finds misspellings nobody listed. Search the brand's words, a text variant such as `brand_words` above (**Match its words** in the console), and set its matching to **Despite typos** (`sift.Matching.FUZZY`). This works on every backend. A keyword field always matches its whole value, so typos in codes are not forgiven.

## Codes with a prefix

Some codes carry a word in front, such as "WAGO 221/413". Its whole value starts with "wago", so a search for "221/413" doesn't find it by its value. Store the code without the prefix, or also search the code's words with **Match its words**, which matches "221" and "413" as words.

## Engines

Every backend compares keyword fields by their whole value in ordinary searches. On Meilisearch and Typesense, sift searches the codes separately from the words and combines every match of both. Each search can have up to 10,000 matches, or fewer than `max_total_hits` on Meilisearch, which is 1,000 by default. Beyond that sift raises `UnsupportedFeature`, for example when very many codes start with a short prefix. See [How many of the words a result needs](../guides/searching.md#how-many-of-the-words-a-result-needs) for the limits. Search boxes with `syntax=True` send the query directly to these two engines, which read codes as words.

## See also

- [Keyword fields](../guides/fields.md#keyword-fields)
- [Search profiles](../guides/relevance.md#search-profiles)
- [Search console](search-console.md)
- [Features per backend](../reference/backends/index.md)
