"""What clients may write. Shared by the HTTP API and the MCP tools."""
from typing import Annotated, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Book(Model):
    title: str = Field(min_length=1, max_length=500)
    authors: List[str] = Field(default_factory=list, max_length=30)
    language: str = Field("", max_length=10)
    publisher: str = Field("", max_length=300)
    year: Optional[int] = Field(None, ge=1400, le=2100)
    pages: Optional[int] = Field(None, ge=1, le=20000)
    description: str = Field("", max_length=10000)


class BookEdit(Book):
    revision: int  # the version the form was opened with


class Copy(Model):
    owner: str = Field("", max_length=60)
    shelf: str = Field("", max_length=60)
    note: str = Field("", max_length=1000)


class NewBook(Model):
    isbn: Optional[str] = None
    book: Book
    copy_: Copy = Field(default_factory=Copy, alias="copy")


class Unresolved(Model):
    isbn: str
    copy_: Copy = Field(default_factory=Copy, alias="copy")
    replace: bool = False  # otherwise the owner and shelf stored first are kept


class Reading(Model):
    person: str = Field(min_length=1, max_length=60)
    status: Literal["want", "reading", "read", "abandoned"]
    rating: Optional[int] = Field(None, ge=1, le=5)
    recall: Optional[int] = Field(None, ge=1, le=5)
    note: str = Field("", max_length=5000)
    vault_note: str = Field("", max_length=300)
    revision: int = 0  # 0 means there was no record for this person yet


class Review(Model):
    summary: str = Field(min_length=20, max_length=5000)
    themes: List[str] = Field(default_factory=list, max_length=12)
    sources: List[Annotated[str, StringConstraints(pattern=r"^https?://[^\s/]+\S*$", max_length=1000)]] = Field(default_factory=list, max_length=12)
    confidence: Literal["high", "medium", "low"]
    author: str = Field(min_length=1, max_length=80)
    replace: bool = False
