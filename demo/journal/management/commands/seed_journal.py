import datetime as dt
import random
from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils.text import slugify

from wagtail.models import Page, Site

from journal.forms import PageIndex
from journal.models import ArticlePage, Author, Category, JournalIndexPage
from journal.sift import AuthorIndex, CategoryIndex
from sift import indexing

from ._journal_text import AUTHORS, CATEGORIES, DRAFTS, SECTIONS, Section

FIRST_DAY = dt.date(2025, 1, 6)
INDEXES = (PageIndex, AuthorIndex, CategoryIndex)


class Command(BaseCommand):
    help = (
        "Create the demo journal (Wagtail's site, its home page, authors, "
        "sections and 60 articles plus a few drafts) and index it "
        "(deterministic; safe to rerun: replaces every page)."
    )

    def handle(self, *args: Any, **options: Any) -> None:
        # Storage first: the pages below are indexed as they commit.
        for index in INDEXES:
            indexing.setup(index)
        self.seed()

    @transaction.atomic
    def seed(self) -> None:
        rng = random.Random(7)
        # Every page below the tree's root, Wagtail's welcome page included;
        # the default Site goes with its root page and is made again.
        for page in Page.objects.filter(depth=2):
            page.delete()
        Site.objects.all().delete()
        home = Page.get_first_root_node().add_child(
            instance=JournalIndexPage(
                title="Journal",
                slug="journal",
                intro=(
                    "Long reads about travel, food, design, science, gardening "
                    "and cities. Every search on this site, and in Wagtail's "
                    "admin, runs on django-sift."
                ),
            )
        )
        Site.objects.create(
            hostname="localhost",
            port=80,
            root_page=home,
            is_default_site=True,
            site_name="django-sift demo journal",
        )
        authors = {
            name: Author.objects.update_or_create(
                name=name, defaults={"role": role, "bio": bio}
            )[0]
            for name, role, bio in AUTHORS
        }
        categories = {
            name: Category.objects.update_or_create(
                name=name, defaults={"description": description}
            )[0]
            for name, description in CATEGORIES.items()
        }
        created = 0
        for name, section in SECTIONS.items():
            for number, (title, intro, topics) in enumerate(section.articles):
                regular, *guests = section.authors
                article = ArticlePage(
                    title=title,
                    slug=slugify(title),
                    date=FIRST_DAY + dt.timedelta(days=rng.randrange(0, 700)),
                    author=authors[
                        regular if rng.random() < 0.6 else rng.choice(guests)
                    ],
                    category=categories[name],
                    intro=intro,
                    body=body(section, rng),
                    featured=number == 0 or rng.random() < 0.08,
                )
                article.tags.add(*topics)
                home.add_child(instance=article)
                article.save_revision().publish()
                created += 1
        for title, name, author, intro in DRAFTS:
            draft = ArticlePage(
                title=title,
                slug=slugify(title),
                date=FIRST_DAY + dt.timedelta(days=720),
                author=authors[author],
                category=categories[name],
                intro=intro,
                body=body(SECTIONS[name], rng),
                live=False,
            )
            home.add_child(instance=draft)
            draft.save_revision()
        transaction.on_commit(self.index)
        self.stdout.write(
            f"Created the journal: {created} articles and {len(DRAFTS)} drafts."
        )

    def index(self) -> None:
        for index in INDEXES:
            indexing.rebuild(index)
        found = PageIndex.search().execute().total
        self.stdout.write(f"Indexed {found} pages, drafts included.")


def body(section: Section, rng: random.Random) -> list[dict[str, Any]]:
    """An article's StreamField: an opening paragraph, two headed sections
    and perhaps a quote, drawn from its section's pieces."""
    paragraphs = rng.sample(section.paragraphs, 5)
    headings = rng.sample(section.headings, 2)
    blocks: list[dict[str, Any]] = [paragraph(paragraphs[0])]
    blocks += [heading(headings[0]), paragraph(paragraphs[1]), paragraph(paragraphs[2])]
    if rng.random() < 0.7:
        text, attribution = rng.choice(section.quotes)
        blocks.append(
            {"type": "quote", "value": {"text": text, "attribution": attribution}}
        )
    blocks += [heading(headings[1]), paragraph(paragraphs[3]), paragraph(paragraphs[4])]
    return blocks


def paragraph(text: str) -> dict[str, Any]:
    return {"type": "paragraph", "value": f"<p>{text}</p>"}


def heading(text: str) -> dict[str, Any]:
    return {"type": "heading", "value": text}
