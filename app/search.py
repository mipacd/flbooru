"""Parses the search box query into a SQLAlchemy filter condition.
Supported syntax:
  cat dog            -> implicit AND (files tagged "cat" AND "dog")
  cat OR dog          -> either tag
  NOT cat  /  -cat    -> exclude a tag
  (cat OR dog) sunset -> grouping with parentheses
  "multi word tag"    -> quoted tag names
  before:2024-01-01   -> uploaded before that date
  after:2024-01-01    -> uploaded after that date (from the next day onward)
"""
import re
from datetime import datetime, timedelta, timezone
from sqlalchemy import and_, not_, or_, true
from .models import Media, Tag
TOKEN_RE = re.compile(r'\(|\)|"[^"]*"|[^\s()]+')
class SearchSyntaxError(Exception):
    pass
class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0
    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None
    def advance(self):
        tok = self.peek()
        self.pos += 1
        return tok
    def parse(self):
        expr = self.parse_or()
        if self.peek() is not None:
            raise SearchSyntaxError(f"Unexpected token: {self.peek()!r}")
        return expr if expr is not None else true()
    def parse_or(self):
        left = self.parse_and()
        while self.peek() and self.peek().upper() == "OR":
            self.advance()
            right = self.parse_and()
            left = or_(left if left is not None else true(),
                      right if right is not None else true())
        return left
    def parse_and(self):
        terms = []
        while self.peek() is not None and self.peek() != ")" and self.peek().upper() != "OR":
            if self.peek().upper() == "AND":
                self.advance()
                continue
            term = self.parse_not()
            if term is not None:
                terms.append(term)
        if not terms:
            return None
        result = terms[0]
        for t in terms[1:]:
            result = and_(result, t)
        return result
    def parse_not(self):
        tok = self.peek()
        if tok and (tok.upper() == "NOT" or tok == "-"):
            self.advance()
            inner = self.parse_not()
            if inner is None:
                raise SearchSyntaxError("Expected a term after NOT")
            return not_(inner)
        return self.parse_factor()
    def parse_factor(self):
        tok = self.advance()
        if tok is None:
            raise SearchSyntaxError("Unexpected end of query")
        if tok == "(":
            expr = self.parse_or()
            if self.peek() != ")":
                raise SearchSyntaxError("Expected a closing parenthesis")
            self.advance()
            return expr if expr is not None else true()
        return self._leaf(tok)
    def _leaf(self, tok):
        if tok.startswith('"') and tok.endswith('"') and len(tok) >= 2:
            tok = tok[1:-1]
        lower = tok.lower()
        if lower.startswith("before:"):
            return self._date_filter(tok[len("before:"):], before=True)
        if lower.startswith("after:"):
            return self._date_filter(tok[len("after:"):], before=False)
        if tok.startswith("-") and len(tok) > 1:
            return not_(Media.tags.any(Tag.name == tok[1:].lower()))
        return Media.tags.any(Tag.name == lower)
    def _date_filter(self, value, before):
        try:
            day = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            raise SearchSyntaxError(f"Invalid date {value!r}; use YYYY-MM-DD")
        if before:
            return Media.uploaded_at < day
        return Media.uploaded_at >= day + timedelta(days=1)
def build_search_condition(query_text):
    """Returns a SQLAlchemy boolean expression for the given query string.
    Raises SearchSyntaxError if the query can't be parsed.
    """
    tokens = TOKEN_RE.findall(query_text)
    if not tokens:
        return true()
    return _Parser(tokens).parse()