"""The search console: django-sift's own pages for configuring search,
organised the way search is thought about (an index, its fields, how
text matches, what search pages offer, what visitors search) rather than
one page per database table.

The pages are plain Django views and templates with their own styles,
shown inside a host's frame: the Django admin's (``hosts.admin_host``).
A host supplies the frame template, how views are wrapped (login,
staff), and the frame's context, so another host (Wagtail's admin, or a
page of its own) needs a frame, not new pages.
"""
