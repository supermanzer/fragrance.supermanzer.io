"""
fragrance/browse.py

Name/house search over the slug columns shared by Recommendation and Fragrance.
The query is normalized with the same slug functions that populate the
columns, so matching is accent-, case- and punctuation-insensitive without a
Postgres extension. Callers must already have filtered the queryset by user.
"""

from django.db.models import Q, QuerySet

from .slugs import slugify_house, slugify_name

SEARCH_MIN_LENGTH = 2
SEARCH_MAX_LENGTH = 100
SEARCH_RESULT_CAP = 25  # unscoped (both lists) search, per list
SEARCH_SCOPED_RESULT_CAP = 100  # single-scope search
SEARCH_SCOPES = ("recommendations", "collection")


def _token_q(*, token: str) -> Q | None:
    clause = Q()
    name_slug = slugify_name(token)
    if name_slug:
        clause |= Q(name_slug__contains=name_slug)
    house_slug = slugify_house(token)
    if house_slug:
        clause |= Q(house_slug__contains=house_slug)
    return clause or None


def matches_identity(*, queryset: QuerySet, q: str) -> QuerySet:
    """
    Every whitespace-separated token must appear in the name slug OR the house
    slug. Tokens that normalize to nothing (pure punctuation) are ignored; a
    query with no usable token matches nothing.
    """
    clauses = [c for c in (_token_q(token=t) for t in q.split()) if c is not None]
    if not clauses:
        return queryset.none()
    for clause in clauses:
        queryset = queryset.filter(clause)
    return queryset
