from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Annotated, Any, Literal
from urllib.parse import parse_qs, urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from video_to_skill.errors import ProcessingError
from video_to_skill.url_security import has_sensitive_url_parameters

CREDENTIAL = re.compile(
    r"\b(?:authorization|api[_-]?key|token|cookie|password|SESSDATA|bili_jct)\b[\"']*\s*[:=]\s*\S+"
    r"|\bBearer\s+[A-Za-z0-9._~+/-]+=*"
    r"|\b(?:sk-|gh[pousr]_)[A-Za-z0-9_-]{16,}\b",
    re.IGNORECASE,
)


def clean_text(value: str) -> str:
    if not value.strip():
        raise ValueError("Text must not be empty")
    if any(unicodedata.category(char) in {"Cc", "Cf"} and char not in "\n\t" for char in value):
        raise ValueError("Text contains control characters")
    if CREDENTIAL.search(value):
        raise ValueError("Text contains credential-like values")
    for url in re.findall(r"https?://[^\s<>\"]+", value):
        parsed = urlsplit(url)
        if parsed.username or parsed.password or has_sensitive_url_parameters(url):
            raise ValueError("Text contains a credential-bearing URL")
    return value.strip()


Text = Annotated[str, Field(min_length=1, max_length=1600), AfterValidator(clean_text)]


def normalize_query(value: str) -> str:
    value = " ".join(unicodedata.normalize("NFKC", clean_text(value)).split())
    if not 3 <= len(value) <= 300 or "://" in value:
        raise ProcessingError("Describe the operation in 3-300 characters; pass URLs with --url")
    return value


def youtube_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.port not in {None, 443}
        or has_sensitive_url_parameters(value)
    ):
        raise ProcessingError("Use a public HTTPS YouTube video URL without credentials")
    if parsed.hostname == "youtu.be":
        video_id = parsed.path.removeprefix("/")
    elif parsed.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        video_id = parse_qs(parsed.query).get("v", [""])[0] if parsed.path == "/watch" else ""
    else:
        raise ProcessingError("Fast learning accepts YouTube video URLs only")
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise ProcessingError("A single YouTube video ID is required")
    return f"https://www.youtube.com/watch?v={video_id}"


def bilibili_url(value: str) -> str:
    value = clean_text(value)
    if re.fullmatch(r"BV[A-Za-z0-9]{10}|av[1-9][0-9]*", value):
        value = f"https://www.bilibili.com/video/{value}"
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.username
        or parsed.password
        or parsed.port not in ({None, 80} if parsed.scheme == "http" else {None, 443})
        or has_sensitive_url_parameters(value)
        or parsed.fragment
    ):
        raise ProcessingError("Use a public HTTPS Bilibili video URL without credentials")
    pages = parse_qs(parsed.query, keep_blank_values=True).get("p", [])
    if len(pages) > 1 or (pages and not re.fullmatch(r"[1-9][0-9]*", pages[0])):
        raise ProcessingError("Bilibili video part must be one positive page number")
    if parsed.hostname == "b23.tv" and re.fullmatch(r"/[A-Za-z0-9]+/?", parsed.path):
        page_query = f"?p={int(pages[0])}" if pages else ""
        return f"https://b23.tv/{parsed.path.strip('/')}{page_query}"
    if parsed.hostname not in {"bilibili.com", "www.bilibili.com", "m.bilibili.com"}:
        raise ProcessingError("Use a Bilibili video URL, BV identifier, or av identifier")
    matched = re.fullmatch(r"/video/(BV[A-Za-z0-9]{10}|av[1-9][0-9]*)/?", parsed.path)
    if matched is None:
        raise ProcessingError("Fast learning requires one Bilibili video or video part")
    page = int(pages[0]) if pages else 1
    return f"https://www.bilibili.com/video/{matched[1]}?p={page}"


def tutorial_url(value: str) -> str:
    if re.fullmatch(r"BV[A-Za-z0-9]{10}|av[1-9][0-9]*", value) or urlsplit(value).hostname in {
        "bilibili.com",
        "www.bilibili.com",
        "m.bilibili.com",
        "b23.tv",
    }:
        return bilibili_url(value)
    return youtube_url(value)


def tutorial_platform(value: str) -> Literal["youtube", "bilibili"]:
    return "bilibili" if urlsplit(tutorial_url(value)).hostname != "www.youtube.com" else "youtube"


class FastModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", allow_inf_nan=False, hide_input_in_errors=True, validate_default=True
    )

    @field_validator("*", mode="after")
    @classmethod
    def safe_strings(cls, value: object) -> object:
        return clean_text(value) if isinstance(value, str) else value


class TutorialChapter(FastModel):
    title: Text
    start: float = Field(ge=0)
    end: float = Field(gt=0)

    @model_validator(mode="after")
    def ordered(self) -> TutorialChapter:
        if self.end <= self.start:
            raise ValueError("Chapter end must follow start")
        return self


class Tutorial(FastModel):
    video_id: str = Field(pattern=r"^(?:[A-Za-z0-9_-]{11}|BV[A-Za-z0-9]{10}|av[1-9][0-9]*)$")
    source_platform: Literal["youtube", "bilibili"] = "youtube"
    avid: str | None = Field(default=None, pattern=r"^(?:BV[A-Za-z0-9]{10}|[1-9][0-9]*)$")
    cid: int | None = Field(default=None, gt=0)
    page: int | None = Field(default=None, gt=0)
    caption_origin: Literal["manual-caption", "auto-caption", "asr", "imported-caption"] | None = (
        None
    )
    title: Text
    creator: str = Field(max_length=300)
    duration: float = Field(gt=0, le=7200)
    language: str = Field(max_length=80)
    automatic: bool
    chapters: list[TutorialChapter] = Field(default_factory=list, max_length=200)
    score: float = 0
    reasons: list[Text] = Field(default_factory=list, max_length=10)
    uploaded: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    platforms: list[str] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def valid_platform_identity(self) -> Tutorial:
        if self.source_platform == "youtube":
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", self.video_id) or any(
                value is not None for value in (self.avid, self.cid, self.page)
            ):
                raise ValueError("YouTube tutorials require a YouTube video identifier")
        elif self.avid is None or self.cid is None or self.page is None:
            raise ValueError("Bilibili tutorials require avid, cid, and page identity")
        elif not re.fullmatch(r"BV[A-Za-z0-9]{10}|av[1-9][0-9]*", self.video_id):
            raise ValueError("Bilibili tutorials require a BV or av identifier")
        elif self.video_id != (self.avid if self.avid.startswith("BV") else f"av{self.avid}"):
            raise ValueError("Bilibili video identifier must match its avid")
        return self

    @field_validator("uploaded")
    @classmethod
    def valid_upload_date(cls, value: str | None) -> str | None:
        if value is not None:
            date.fromisoformat(value)
        return value

    @model_serializer(mode="wrap")
    def omit_unknown(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if self.source_platform == "youtube":
            for key in ("source_platform", "avid", "cid", "page"):
                data.pop(key, None)
        if self.caption_origin is None:
            data.pop("caption_origin", None)
        return {
            key: value
            for key, value in data.items()
            if key not in {"uploaded", "platforms"} or value
        }

    @property
    def url(self) -> str:
        if self.source_platform == "bilibili":
            return f"https://www.bilibili.com/video/{self.video_id}?p={self.page}"
        return f"https://www.youtube.com/watch?v={self.video_id}"

    @property
    def cache_identity(self) -> str | list[str | int]:
        if self.source_platform == "bilibili":
            assert self.cid is not None
            return ["bilibili", self.cid]
        return self.video_id


class Cue(FastModel):
    id: str = Field(pattern=r"^cue-[0-9]+$")
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    text: Text

    @model_validator(mode="after")
    def ordered(self) -> Cue:
        if self.end <= self.start:
            raise ValueError("Caption end must follow start")
        return self


class Claim(FastModel):
    text: Text
    cue_id: str = Field(pattern=r"^cue-[0-9]+$")
    quote: Text


class Step(FastModel):
    action: Claim
    shortcut: Claim | None = None
    menu: Claim | None = None
    verify: Claim | None = None
    recover: Claim | None = None

    def claims(self) -> list[Claim]:
        return [
            claim
            for claim in (self.action, self.shortcut, self.menu, self.verify, self.recover)
            if claim is not None
        ]


class Draft(FastModel):
    steps: list[Step] = Field(min_length=1, max_length=8)
    limitations: list[Text] = Field(default_factory=list, max_length=8)


class Lesson(FastModel):
    schema_version: Literal[1] = 1
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    query: str = Field(min_length=3, max_length=300)
    tutorial: Tutorial
    cues: list[Cue] = Field(min_length=1, max_length=160)
    draft: Draft | None
    mode: Literal["pending", "excerpts", "host", "model"]
    created_at: float = Field(gt=0)

    @property
    def ready(self) -> bool:
        return self.mode == "host" and self.draft is not None

    def require_draft(self) -> Draft:
        if not self.ready or self.draft is None:
            raise ProcessingError(
                "Operation requires a host subagent draft; submit-operation before using or saving it"
            )
        return self.draft

    @model_validator(mode="after")
    def grounded(self) -> Lesson:
        by_id = {cue.id: cue for cue in self.cues}
        if len(by_id) != len(self.cues):
            raise ValueError("Duplicate caption identifiers")
        if any(cue.end > self.tutorial.duration + 1 for cue in self.cues):
            raise ValueError("Caption extends beyond the video")
        if self.mode == "pending":
            if self.draft is not None:
                raise ValueError("Pending evidence cannot contain an authored draft")
            return self
        if self.draft is None:
            raise ValueError("An authored lesson requires a draft")
        for step in self.draft.steps:
            for claim in step.claims():
                cue = by_id.get(claim.cue_id)
                if cue is None or claim.quote not in cue.text:
                    raise ValueError("Every claim must quote its referenced caption exactly")
            for precise in (step.shortcut, step.menu):
                if precise and precise.text not in precise.quote:
                    raise ValueError(
                        "Shortcuts and menu labels must appear verbatim in their evidence"
                    )
        return self


class OperationResult(FastModel):
    lesson_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    draft: Draft
