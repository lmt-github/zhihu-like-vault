from datetime import datetime

from pydantic import BaseModel, Field, HttpUrl


class ZhihuAuthor(BaseModel):
    name: str | None = None
    url: HttpUrl | None = None
    headline: str | None = None
    bio: str | None = None


class ZhihuComment(BaseModel):
    author_name: str | None = None
    content: str
    vote_count: int | None = None
    created_at: datetime | None = None
    url: HttpUrl | None = None


class LikedAnswerRecord(BaseModel):
    question_title: str
    question_url: HttpUrl | None = None
    answer_url: HttpUrl
    answer_id: str | None = None
    author: ZhihuAuthor = Field(default_factory=ZhihuAuthor)
    answer_excerpt: str | None = None
    answer_content_markdown: str | None = None
    answer_created_at: datetime | None = None
    answer_updated_at: datetime | None = None
    liked_at: datetime | None = None
    vote_count: int | None = None
    top_comments: list[ZhihuComment] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    captured_at: datetime = Field(default_factory=datetime.now)
    source_profile_url: HttpUrl | None = None
    raw_snapshot_path: str | None = None
    content_hash: str | None = None
