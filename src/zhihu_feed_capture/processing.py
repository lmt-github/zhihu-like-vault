from __future__ import annotations

import hashlib
import html
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import ParseResult, urlparse, urlunparse

from zhihu_feed_capture.config import Settings


ANSWER_PATH_RE = re.compile(r"^/question/(?P<question_id>\d+)/answer/(?P<answer_id>\d+)/?$")
SPACE_RE = re.compile(r"\s+")
SAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
TAG_RE = re.compile(r"<[^>]+>")
DATETIME_RE = re.compile(r"(?P<date>\d{4}[-/]\d{1,2}[-/]\d{1,2})(?:[ T](?P<time>\d{1,2}:\d{2}(?::\d{2})?))?")
ANSWER_ITEM_RE = re.compile(r'<div class="[^"]*\bContentItem\b[^"]*\bAnswerItem\b[^"]*"')
ATTR_RE_TEMPLATE = r'{name}="([^"]*)"'
ITEMPROP_TEXT_RE = re.compile(
    r'<span[^>]*\bitemprop="text"[^>]*>(?P<content>.*?)</span>',
    re.DOTALL,
)
META_CONTENT_RE_TEMPLATE = r'<meta[^>]*\bitemprop="{name}"[^>]*\bcontent="([^"]*)"'
LINK_TITLE_RE = re.compile(
    r'data-za-detail-view-element_name="Title"[^>]*>(?P<title>.*?)</a>',
    re.DOTALL,
)
LIKED_AT_RE = re.compile(
    r'ActivityItem-metaTitle">赞同了回答</span>\s*<span>(?P<liked_at>[^<]+)</span>'
)


@dataclass(frozen=True)
class ProcessResult:
    processed_path: Path
    markdown_index_path: Path | None
    markdown_files: list[Path]
    source_files: list[Path]
    record_count: int
    duplicate_count: int


@dataclass(frozen=True)
class MarkdownExportResult:
    input_path: Path
    markdown_index_path: Path
    markdown_files: list[Path]
    record_count: int


@dataclass
class ProcessedAnswer:
    question_title: str
    question_url: str
    answer_url: str
    question_id: str
    answer_id: str
    content_hash: str
    author_name: str | None = None
    author_url: str | None = None
    vote_count: int | None = None
    comment_count: int | None = None
    answer_created_at: str | None = None
    answer_updated_at: str | None = None
    captured_at: str | None = None
    source_profile_url: str | None = None
    raw_snapshot_paths: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=lambda: ["zhihu", "liked-answer"])
    answer_excerpt: str | None = None
    answer_content_markdown: str | None = None
    liked_at: str | None = None
    author_headline: str | None = None
    top_comments: list[dict[str, Any]] = field(default_factory=list)


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _json_default(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _normalize_space(value: str | None) -> str:
    return SPACE_RE.sub(" ", (value or "").strip())


def _attr(pattern_name: str, html_fragment: str) -> str | None:
    match = re.search(ATTR_RE_TEMPLATE.format(name=re.escape(pattern_name)), html_fragment)
    if not match:
        return None
    return html.unescape(match.group(1)).strip()


def _meta_content(itemprop: str, html_fragment: str) -> str | None:
    match = re.search(META_CONTENT_RE_TEMPLATE.format(name=re.escape(itemprop)), html_fragment)
    if not match:
        return None
    return html.unescape(match.group(1)).strip()


def _data_zop(html_fragment: str) -> dict[str, Any]:
    raw_value = _attr("data-zop", html_fragment)
    if not raw_value:
        return {}
    try:
        value = json.loads(raw_value)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _html_to_text(html_fragment: str) -> str:
    html_fragment = re.sub(r"</(p|div|li|h[1-6]|blockquote)>", "\n", html_fragment, flags=re.I)
    html_fragment = re.sub(r"<br\s*/?>", "\n", html_fragment, flags=re.I)
    text = TAG_RE.sub("", html_fragment)
    text = html.unescape(text)
    lines = [_normalize_space(line) for line in text.splitlines()]
    return "\n\n".join(line for line in lines if line)


def _image_url_from_attrs(attrs: dict[str, Any]) -> str | None:
    for name in ("data-original", "data-actualsrc", "data-src", "src"):
        value = attrs.get(name)
        if isinstance(value, str) and value.strip():
            raw_url = value.strip()
            break
    else:
        srcset = attrs.get("srcset") or attrs.get("data-srcset")
        raw_url = ""
        if isinstance(srcset, str) and srcset.strip():
            raw_url = srcset.split(",", maxsplit=1)[0].strip().split(" ", maxsplit=1)[0]

    if not raw_url or raw_url.startswith("data:"):
        return None
    if raw_url.startswith("//"):
        return f"https:{raw_url}"
    return raw_url


def _image_dedupe_key(image_url: str) -> str:
    parsed = urlparse(image_url)
    if parsed.netloc:
        return f"{parsed.netloc.lower()}{parsed.path}"
    return image_url.split("?", maxsplit=1)[0]


def _escape_markdown_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _html_to_markdown(html_fragment: str) -> str:
    try:
        from bs4 import BeautifulSoup
        from bs4.element import NavigableString, Tag
    except ImportError:
        return _html_to_text(html_fragment)

    soup = BeautifulSoup(html_fragment, "html.parser")
    block_tags = {
        "address",
        "article",
        "aside",
        "blockquote",
        "div",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "li",
        "p",
        "pre",
        "section",
        "tr",
    }
    skip_tags = {"script", "style"}
    seen_image_keys: set[str] = set()

    def render(node: Any) -> str:
        if isinstance(node, NavigableString):
            return html.unescape(str(node))
        if not isinstance(node, Tag):
            return ""

        name = (node.name or "").lower()
        if name in skip_tags:
            return ""
        if name == "br":
            return "\n"
        if name == "img":
            image_url = _image_url_from_attrs(dict(node.attrs))
            if not image_url:
                return ""
            image_key = _image_dedupe_key(image_url)
            if image_key in seen_image_keys:
                return ""
            seen_image_keys.add(image_key)
            alt = _escape_markdown_label(_normalize_space(node.get("alt")))
            return f"\n\n![{alt}]({image_url})\n\n"

        child_text = "".join(render(child) for child in node.children)
        if name == "a":
            href = str(node.get("href") or "").strip()
            label = _normalize_space(child_text)
            if href.startswith("//"):
                href = f"https:{href}"
            if href and label and href != label:
                return f"[{_escape_markdown_label(label)}]({href})"
            return label
        if name in {"strong", "b"}:
            text = _normalize_space(child_text)
            return f"**{text}**" if text else ""
        if name in {"em", "i"}:
            text = _normalize_space(child_text)
            return f"*{text}*" if text else ""
        if name == "code":
            text = child_text.strip()
            return f"`{text}`" if text else ""
        if name == "li":
            text = child_text.strip()
            return f"\n- {text}\n" if text else ""
        if name in block_tags:
            text = child_text.strip()
            return f"\n\n{text}\n\n" if text else ""
        return child_text

    markdown = "".join(render(child) for child in soup.children)
    markdown = html.unescape(markdown)
    markdown = re.sub(r"[ \t]+\n", "\n", markdown)
    markdown = re.sub(r"\n[ \t]+", "\n", markdown)
    markdown = re.sub(r"[ \t]{2,}", " ", markdown)
    markdown = re.sub(r"\n{3,}", "\n\n", markdown)
    return markdown.strip()


def _to_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _looks_like_placeholder(text: str) -> bool:
    stripped = text.strip()
    return not stripped or stripped in {"...", "…", "-", "_", "|"}


def _canonical_url(raw_url: str) -> str | None:
    raw_url = raw_url.strip()
    if not raw_url:
        return None

    parsed = urlparse(raw_url)
    if not parsed.scheme and raw_url.startswith("//"):
        parsed = urlparse(f"https:{raw_url}")
    if not parsed.scheme:
        parsed = urlparse(f"https://{raw_url.lstrip('/')}")

    netloc = parsed.netloc.lower()
    if netloc in {"zhihu.com", "www.zhihu.com"}:
        netloc = "www.zhihu.com"
    if netloc != "www.zhihu.com":
        return None

    path = parsed.path.rstrip("/") or "/"
    normalized = ParseResult(
        scheme="https",
        netloc=netloc,
        path=path,
        params="",
        query="",
        fragment="",
    )
    return urlunparse(normalized)


def _answer_ids(answer_url: str) -> tuple[str, str] | None:
    match = ANSWER_PATH_RE.match(urlparse(answer_url).path)
    if not match:
        return None
    return match.group("question_id"), match.group("answer_id")


def _content_hash(answer_url: str) -> str:
    return hashlib.sha256(answer_url.encode("utf-8")).hexdigest()


def _record_key(record: ProcessedAnswer) -> str:
    return record.answer_id or record.answer_url


def _same_profile_url(candidate_url: str | None, profile_url: str) -> bool:
    if not candidate_url:
        return False
    candidate = urlparse(candidate_url)
    profile = urlparse(profile_url)
    return (
        candidate.netloc.lower() == profile.netloc.lower()
        and candidate.path.rstrip("/") == profile.path.rstrip("/")
    )


def _probe_matches_profile(probe: dict[str, Any], settings: Settings) -> bool:
    return _same_profile_url(probe.get("start_url"), settings.profile_url) or _same_profile_url(
        probe.get("final_url"),
        settings.profile_url,
    )


def _timestamp_to_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
        if value.isdigit():
            value = int(value)
        else:
            return value
    if isinstance(value, (int, float)):
        timestamp = float(value)
        if timestamp > 10_000_000_000:
            timestamp = timestamp / 1000
        try:
            return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")
        except (OSError, OverflowError, ValueError):
            return None
    return None


def _datetime_sort_value(value: str | None) -> float:
    if not value:
        return 0.0

    raw_value = value.strip()
    if not raw_value:
        return 0.0

    if raw_value.isdigit():
        timestamp = float(raw_value)
        return timestamp / 1000 if timestamp > 10_000_000_000 else timestamp

    match = DATETIME_RE.search(raw_value)
    if match:
        date_text = match.group("date").replace("/", "-")
        time_text = match.group("time") or "00:00"
        try:
            return datetime.fromisoformat(f"{date_text} {time_text}").timestamp()
        except ValueError:
            pass

    try:
        parsed = datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return parsed.timestamp()


def _liked_order_key(record: ProcessedAnswer) -> tuple[float, float, str]:
    return (
        _datetime_sort_value(record.liked_at),
        _datetime_sort_value(record.captured_at),
        record.answer_id or "",
    )


def _sort_by_liked_order(records: list[ProcessedAnswer]) -> list[ProcessedAnswer]:
    return sorted(records, key=_liked_order_key, reverse=True)


def _first_string(*values: Any) -> str | None:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)):
            return str(value)
    return None


def _first_int(*values: Any) -> int | None:
    for value in values:
        if value is None:
            continue
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value)
        if isinstance(value, str):
            parsed = _to_int(value.strip())
            if parsed is not None:
                return parsed
    return None


def _load_probe(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON probe file: {path}") from exc


def _probe_source_paths(probe: dict[str, Any], probe_path: Path) -> list[str]:
    paths = [str(probe_path)]
    for key in ("html_path", "screenshot_path", "summary_path"):
        raw_path = probe.get(key)
        if raw_path:
            path = str(raw_path)
            if path not in paths:
                paths.append(path)
    return paths


def _detail_source_paths(detail: dict[str, Any], detail_path: Path) -> list[str]:
    paths = [str(detail_path)]
    for key in ("html_path", "screenshot_path", "summary_path"):
        raw_path = detail.get(key)
        if raw_path:
            path = str(raw_path)
            if path not in paths:
                paths.append(path)
    return paths


def _detail_has_usable_content(detail: dict[str, Any]) -> bool:
    if detail.get("answer_content_markdown"):
        return True
    if detail.get("question_title"):
        return True
    if detail.get("author_name"):
        return True
    comments = detail.get("top_comments")
    return isinstance(comments, list) and bool(comments)


def _probe_html_paths(probe: dict[str, Any], probe_path: Path) -> list[Path]:
    html_paths: list[Path] = []
    raw_path = probe.get("html_path")
    if raw_path:
        path = Path(str(raw_path))
        candidates = [path]
        if not path.is_absolute():
            candidates.append(Path.cwd() / path)
            candidates.append(probe_path.parent / path.name)
        for candidate in candidates:
            if candidate.exists() and candidate not in html_paths:
                html_paths.append(candidate)
                break
    return html_paths


def _iter_probe_links(probe: dict[str, Any]) -> list[dict[str, Any]]:
    answer_links = probe.get("answer_links")
    if isinstance(answer_links, list):
        return [link for link in answer_links if isinstance(link, dict)]

    links = probe.get("links")
    if isinstance(links, list):
        return [link for link in links if isinstance(link, dict)]
    return []


def _answer_item_chunks(html_text: str) -> list[str]:
    matches = list(ANSWER_ITEM_RE.finditer(html_text))
    chunks: list[str] = []
    for index, match in enumerate(matches):
        start = match.start()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(html_text)
        chunks.append(html_text[start:end])
    return chunks


def _extract_answer_details_from_chunk(chunk: str) -> dict[str, Any] | None:
    answer_id = _attr("name", chunk)
    if not answer_id:
        return None

    data_zop = _data_zop(chunk)
    question_title = data_zop.get("title") if isinstance(data_zop.get("title"), str) else None
    if question_title is None:
        question_title = _meta_content("name", chunk)
    if question_title is None:
        title_match = LINK_TITLE_RE.search(chunk)
        if title_match:
            question_title = _html_to_text(title_match.group("title"))

    text_match = ITEMPROP_TEXT_RE.search(chunk)
    answer_text = _html_to_markdown(text_match.group("content")) if text_match else None

    liked_at_match = LIKED_AT_RE.search(chunk)
    liked_at = liked_at_match.group("liked_at").strip() if liked_at_match else None

    return {
        "answer_id": answer_id,
        "question_title": question_title,
        "answer_content_markdown": answer_text,
        "answer_excerpt": answer_text,
        "author_name": data_zop.get("authorName"),
        "vote_count": _to_int(_meta_content("upvoteCount", chunk)),
        "comment_count": _to_int(_meta_content("commentCount", chunk)),
        "answer_created_at": _meta_content("dateCreated", chunk),
        "answer_updated_at": _meta_content("dateModified", chunk),
        "liked_at": liked_at,
    }


def _extract_answer_details(probe: dict[str, Any], probe_path: Path) -> dict[str, dict[str, Any]]:
    details: dict[str, dict[str, Any]] = {}
    for html_path in _probe_html_paths(probe, probe_path):
        html_text = html_path.read_text(encoding="utf-8")
        for chunk in _answer_item_chunks(html_text):
            detail = _extract_answer_details_from_chunk(chunk)
            if not detail:
                continue
            answer_id = str(detail["answer_id"])
            existing = details.get(answer_id, {})
            details[answer_id] = {**existing, **{k: v for k, v in detail.items() if v}}
    return details


def _activity_items_from_payload(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if not isinstance(value, dict):
        return []
    data = value.get("data")
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def _iter_activity_items(probe: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for page in probe.get("activity_pages", []):
        if not isinstance(page, dict):
            continue
        items.extend(_activity_items_from_payload(page.get("json")))
    return items


def _activity_target(activity: dict[str, Any]) -> dict[str, Any] | None:
    target = activity.get("target")
    if isinstance(target, dict):
        return target
    # Some Zhihu payloads wrap the real answer under content/attached_info.
    for key in ("content", "attached_info", "object"):
        value = activity.get(key)
        if isinstance(value, dict) and str(value.get("type", "")).lower() == "answer":
            return value
    return None


def _activity_is_liked_answer(activity: dict[str, Any], target: dict[str, Any]) -> bool:
    if str(target.get("type", "")).lower() != "answer":
        return False
    text_fields = " ".join(
        str(activity.get(key) or "")
        for key in ("action_text", "verb", "verb_text", "action", "type")
    )
    if "赞同" in text_fields or "vote" in text_fields.lower():
        return True
    return False


def _question_from_target(target: dict[str, Any]) -> dict[str, Any]:
    question = target.get("question")
    return question if isinstance(question, dict) else {}


def _author_from_target(target: dict[str, Any]) -> dict[str, Any]:
    author = target.get("author")
    return author if isinstance(author, dict) else {}


def _url_from_author(author: dict[str, Any]) -> str | None:
    raw_url = _first_string(author.get("url"), author.get("url_token"), author.get("user_url"))
    if not raw_url:
        return None
    if raw_url.startswith("http"):
        return raw_url
    return f"https://www.zhihu.com/people/{raw_url.strip('/')}"


def _html_content_from_target(target: dict[str, Any]) -> str | None:
    raw_content = _first_string(
        target.get("content"),
        target.get("content_html"),
        target.get("excerpt"),
        target.get("excerpt_new"),
    )
    if not raw_content:
        return None
    return _html_to_markdown(raw_content)


def _answer_from_activity(
    activity: dict[str, Any],
    probe: dict[str, Any],
    probe_path: Path,
) -> ProcessedAnswer | None:
    target = _activity_target(activity)
    if target is None or not _activity_is_liked_answer(activity, target):
        return None

    question = _question_from_target(target)
    answer_id = _first_string(target.get("id"), target.get("answer_id"))
    question_id = _first_string(
        question.get("id"),
        target.get("question_id"),
        activity.get("question_id"),
    )
    if not answer_id or not question_id:
        return None

    answer_url = f"https://www.zhihu.com/question/{question_id}/answer/{answer_id}"
    question_title = _first_string(
        question.get("title"),
        target.get("question_title"),
        target.get("title"),
    ) or f"Zhihu question {question_id}"
    author = _author_from_target(target)
    content = _html_content_from_target(target)
    excerpt = _html_to_text(_first_string(target.get("excerpt"), target.get("excerpt_new")) or "")
    liked_at = _timestamp_to_text(
        activity.get("created_time") or activity.get("created_at") or activity.get("time")
    )

    return ProcessedAnswer(
        question_title=_normalize_space(question_title),
        question_url=f"https://www.zhihu.com/question/{question_id}",
        answer_url=answer_url,
        question_id=question_id,
        answer_id=answer_id,
        content_hash=_content_hash(answer_url),
        author_name=_first_string(author.get("name"), author.get("fullname")),
        author_url=_url_from_author(author),
        vote_count=_first_int(
            target.get("voteup_count"),
            target.get("vote_count"),
            target.get("upvote_count"),
        ),
        comment_count=_first_int(target.get("comment_count")),
        answer_created_at=_timestamp_to_text(target.get("created_time") or target.get("created_at")),
        answer_updated_at=_timestamp_to_text(target.get("updated_time") or target.get("updated_at")),
        captured_at=probe.get("captured_at") or _now_iso(),
        source_profile_url=probe.get("start_url") or probe.get("final_url"),
        raw_snapshot_paths=_probe_source_paths(probe, probe_path),
        answer_excerpt=excerpt or content,
        answer_content_markdown=content,
        liked_at=liked_at,
        author_headline=_first_string(author.get("headline"), author.get("description")),
    )


def _activity_records(probe: dict[str, Any], probe_path: Path) -> list[ProcessedAnswer]:
    records: list[ProcessedAnswer] = []
    seen: set[str] = set()
    for activity in _iter_activity_items(probe):
        record = _answer_from_activity(activity, probe, probe_path)
        if record is None or record.answer_id in seen:
            continue
        seen.add(record.answer_id)
        records.append(record)
    return records


def _longer_or_missing(current: str | None, incoming: str | None) -> bool:
    return bool(incoming) and (not current or len(incoming) > len(current))


def _apply_answer_details(
    record: ProcessedAnswer,
    detail: dict[str, Any] | None,
    *,
    prefer_longer_content: bool = False,
) -> ProcessedAnswer:
    if not detail:
        return record

    for field_name in (
        "question_title",
        "author_name",
        "author_url",
        "author_headline",
        "vote_count",
        "comment_count",
        "answer_created_at",
        "answer_updated_at",
        "liked_at",
        "answer_excerpt",
        "answer_content_markdown",
    ):
        value = detail.get(field_name)
        if value is None:
            continue
        current = getattr(record, field_name)
        if field_name == "question_title":
            if not _looks_like_placeholder(str(value)):
                setattr(record, field_name, value)
        elif field_name == "answer_content_markdown" and prefer_longer_content:
            if _longer_or_missing(current, value):
                setattr(record, field_name, value)
        elif field_name == "answer_excerpt" and prefer_longer_content:
            if current is None:
                setattr(record, field_name, value)
        elif current is None:
            setattr(record, field_name, value)

    comments = detail.get("top_comments")
    if isinstance(comments, list) and comments:
        record.top_comments = [comment for comment in comments if isinstance(comment, dict)]

    for path in detail.get("raw_snapshot_paths", []):
        if isinstance(path, str) and path not in record.raw_snapshot_paths:
            record.raw_snapshot_paths.append(path)
    return record


def _answer_from_link(
    link: dict[str, Any],
    probe: dict[str, Any],
    probe_path: Path,
) -> ProcessedAnswer | None:
    answer_url = _canonical_url(str(link.get("href", "")))
    if answer_url is None:
        return None

    ids = _answer_ids(answer_url)
    if ids is None:
        return None

    question_id, answer_id = ids
    question_title = _normalize_space(str(link.get("text", "")))
    if _looks_like_placeholder(question_title):
        question_title = f"Zhihu question {question_id}"

    return ProcessedAnswer(
        question_title=question_title,
        question_url=f"https://www.zhihu.com/question/{question_id}",
        answer_url=answer_url,
        question_id=question_id,
        answer_id=answer_id,
        content_hash=_content_hash(answer_url),
        captured_at=probe.get("captured_at") or _now_iso(),
        source_profile_url=probe.get("start_url") or probe.get("final_url"),
        raw_snapshot_paths=_probe_source_paths(probe, probe_path),
    )


def _merge_records(existing: ProcessedAnswer, incoming: ProcessedAnswer) -> ProcessedAnswer:
    if not _looks_like_placeholder(incoming.question_title) and (
        _looks_like_placeholder(existing.question_title)
        or len(incoming.question_title) > len(existing.question_title)
    ):
        existing.question_title = incoming.question_title
    if existing.captured_at is None or (
        incoming.captured_at is not None and incoming.captured_at < existing.captured_at
    ):
        existing.captured_at = incoming.captured_at

    if existing.source_profile_url is None:
        existing.source_profile_url = incoming.source_profile_url

    for field_name in (
        "author_name",
        "author_url",
        "vote_count",
        "comment_count",
        "answer_created_at",
        "answer_updated_at",
        "liked_at",
        "answer_excerpt",
        "answer_content_markdown",
        "author_headline",
    ):
        existing_value = getattr(existing, field_name)
        incoming_value = getattr(incoming, field_name)
        if incoming_value is None:
            continue
        if field_name == "answer_content_markdown":
            if _longer_or_missing(existing_value, incoming_value):
                setattr(existing, field_name, incoming_value)
            continue
        if field_name == "answer_excerpt":
            if existing_value is None or (
                isinstance(incoming_value, str)
                and isinstance(existing_value, str)
                and len(incoming_value) > len(existing_value)
            ):
                setattr(existing, field_name, incoming_value)
            continue
        if existing_value is None:
            setattr(existing, field_name, incoming_value)

    if not existing.top_comments and incoming.top_comments:
        existing.top_comments = incoming.top_comments

    for path in incoming.raw_snapshot_paths:
        if path not in existing.raw_snapshot_paths:
            existing.raw_snapshot_paths.append(path)
    return existing


def latest_probe_file(settings: Settings) -> Path | None:
    probe_dir = settings.raw_data_dir / "probes"
    if not probe_dir.exists():
        return None

    probe_files = sorted(
        probe_dir.glob("*-probe-*.json"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    return probe_files[0] if probe_files else None


def discover_probe_files(
    settings: Settings,
    *,
    all_probes: bool,
    input_path: Path | None,
    profile_only: bool = True,
) -> list[Path]:
    if input_path is not None:
        return [input_path]

    probe_dir = settings.raw_data_dir / "probes"
    if all_probes:
        paths = sorted(probe_dir.glob("*-probe-*.json")) if probe_dir.exists() else []
        if not profile_only:
            return paths
        profile_paths: list[Path] = []
        for path in paths:
            try:
                if _probe_matches_profile(_load_probe(path), settings):
                    profile_paths.append(path)
            except ValueError:
                continue
        return profile_paths

    latest = latest_probe_file(settings)
    if latest is None:
        return []
    if profile_only:
        paths = (
            sorted(
                probe_dir.glob("*-probe-*.json"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
            if probe_dir.exists()
            else []
        )
        for path in paths:
            try:
                if _probe_matches_profile(_load_probe(path), settings):
                    return [path]
            except ValueError:
                continue
        return []
    return [latest]


def _latest_answer_details(settings: Settings) -> dict[str, dict[str, Any]]:
    detail_dir = settings.raw_data_dir / "answers"
    if not detail_dir.exists():
        return {}

    details: dict[str, dict[str, Any]] = {}
    for detail_path in sorted(
        detail_dir.glob("answer-*-*.json"),
        key=lambda path: path.stat().st_mtime,
    ):
        detail = _load_probe(detail_path)
        if not _detail_has_usable_content(detail):
            continue
        answer_id = str(detail.get("answer_id") or "").strip()
        if not answer_id:
            continue
        detail = _apply_detail_html_content(detail, detail_path)
        detail["raw_snapshot_paths"] = _detail_source_paths(detail, detail_path)
        details[answer_id] = detail
    return details


def _resolve_snapshot_path(raw_path: str | None, base_path: Path) -> Path | None:
    if not raw_path:
        return None

    path = Path(str(raw_path))
    candidates = [path]
    if not path.is_absolute():
        candidates.append(Path.cwd() / path)
        candidates.append(base_path.parent / path.name)
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _select_answer_content_from_html(html_text: str, answer_id: str | None) -> str | None:
    try:
        from bs4 import BeautifulSoup
        from bs4.element import Tag
    except ImportError:
        return None

    soup = BeautifulSoup(html_text, "html.parser")
    root: Tag | BeautifulSoup = soup
    if answer_id:
        anchor = soup.select_one(f'[name="{answer_id}"]')
        if anchor is not None:
            for parent in anchor.parents:
                if not isinstance(parent, Tag):
                    continue
                classes = parent.get("class") or []
                if (
                    parent.name == "article"
                    or "AnswerItem" in classes
                    or "ContentItem" in classes
                ):
                    root = parent
                    break

    if root is soup:
        root = (
            soup.select_one(".AnswerItem, .ContentItem, article")
            or soup.body
            or soup
        )

    content_element = root.select_one(
        "span[itemprop='text'], .RichContent-inner, .RichText, "
        ".QuestionAnswer-content, .ContentItem-content"
    )
    return str(content_element) if content_element is not None else None


def _apply_detail_html_content(detail: dict[str, Any], detail_path: Path) -> dict[str, Any]:
    html_path = _resolve_snapshot_path(
        str(detail.get("html_path") or ""),
        detail_path,
    )
    if html_path is None:
        return detail

    try:
        html_text = html_path.read_text(encoding="utf-8")
    except OSError:
        return detail

    html_fragment = _select_answer_content_from_html(
        html_text,
        str(detail.get("answer_id") or "").strip() or None,
    )
    if not html_fragment:
        return detail

    markdown = _html_to_markdown(html_fragment)
    current = detail.get("answer_content_markdown")
    if markdown and (
        not isinstance(current, str)
        or "![" in markdown
        or len(markdown) > len(current)
    ):
        detail["answer_content_markdown"] = markdown
        detail["answer_excerpt"] = _html_to_text(html_fragment)[:360] or detail.get(
            "answer_excerpt"
        )
    return detail


def _apply_detail_snapshots(records: list[ProcessedAnswer], settings: Settings) -> None:
    details = _latest_answer_details(settings)
    if not details:
        return

    for record in records:
        _apply_answer_details(
            record,
            details.get(record.answer_id),
            prefer_longer_content=True,
        )


def build_processed_answers(
    probe_paths: list[Path],
    *,
    settings: Settings | None = None,
) -> tuple[list[ProcessedAnswer], int]:
    records_by_key: dict[str, ProcessedAnswer] = {}
    duplicate_count = 0

    for probe_path in probe_paths:
        probe = _load_probe(probe_path)
        answer_details = _extract_answer_details(probe, probe_path)
        activity_records = _activity_records(probe, probe_path)
        link_records: list[ProcessedAnswer] = []
        if not activity_records:
            for link in _iter_probe_links(probe):
                record = _answer_from_link(link, probe, probe_path)
                if record is not None:
                    link_records.append(record)

        for record in activity_records or link_records:
            record = _apply_answer_details(
                record,
                answer_details.get(record.answer_id),
                prefer_longer_content=True,
            )

            key = _record_key(record)
            if key in records_by_key:
                duplicate_count += 1
                records_by_key[key] = _merge_records(records_by_key[key], record)
                continue
            records_by_key[key] = record

    records = _sort_by_liked_order(list(records_by_key.values()))
    if settings is not None:
        _apply_detail_snapshots(records, settings)
    return records, duplicate_count


def write_processed_json(records: list[ProcessedAnswer], settings: Settings) -> Path:
    settings.processed_data_dir.mkdir(parents=True, exist_ok=True)
    path = settings.processed_data_dir / "liked_answers.json"
    payload = {
        "generated_at": _now_iso(),
        "record_count": len(records),
        "records": [asdict(record) for record in records],
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default),
        encoding="utf-8",
    )
    return path


def _escape_yaml(value: str | None) -> str:
    if value is None:
        return '""'
    return json.dumps(value, ensure_ascii=False)


def _slugify(value: str, fallback: str) -> str:
    value = _normalize_space(value)
    value = SAFE_FILENAME_RE.sub("-", value)
    value = value.strip(" .-")
    if not value:
        value = fallback
    if len(value) > 72:
        value = value[:72].rstrip(" .-")
    return value


def _markdown_filename(
    record: ProcessedAnswer,
    sequence_number: int | None = None,
    width: int = 3,
) -> str:
    slug = _slugify(record.question_title, f"zhihu-answer-{record.answer_id}")
    if sequence_number is not None:
        return f"{sequence_number:0{width}d} - {slug}.md"
    return f"{slug}.md"


def _unique_markdown_filename(
    record: ProcessedAnswer,
    used: set[str],
    *,
    sequence_number: int | None = None,
    width: int = 3,
) -> str:
    base = _slugify(record.question_title, f"zhihu-answer-{record.answer_id}")
    prefix = f"{sequence_number:0{width}d} - " if sequence_number is not None else ""
    candidates = [f"{prefix}{base}.md"]
    if record.author_name:
        author_slug = _slugify(record.author_name, record.answer_id)
        candidates.append(f"{prefix}{base} - {author_slug}.md")
    candidates.append(f"{prefix}{base} - {record.answer_id}.md")

    for candidate in candidates:
        if candidate not in used:
            used.add(candidate)
            return candidate

    index = 2
    while True:
        candidate = f"{prefix}{base} - {record.answer_id}-{index}.md"
        if candidate not in used:
            used.add(candidate)
            return candidate
        index += 1


def _markdown_tags(tags: list[str]) -> str:
    return "\n".join(f"  - {tag}" for tag in tags)


def _markdown_link_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _comment_text(comment: dict[str, Any], key: str) -> str:
    value = comment.get(key)
    return _normalize_space(str(value)) if value is not None else ""


def _comments_markdown(comments: list[dict[str, Any]]) -> str:
    if not comments:
        return "_No top comments have been captured yet._"

    lines: list[str] = []
    for index, comment in enumerate(comments, start=1):
        author = _comment_text(comment, "author_name") or "Unknown"
        content = _comment_text(comment, "content")
        vote_count = comment.get("vote_count")
        vote_text = f", {vote_count} likes" if vote_count is not None else ""
        created_at = _comment_text(comment, "created_at")
        created_text = f", {created_at}" if created_at else ""
        lines.append(f"{index}. **{author}**{vote_text}{created_text}\n\n   {content}")
    return "\n\n".join(lines)


def _record_markdown(record: ProcessedAnswer) -> str:
    body = record.answer_content_markdown or "_Answer content has not been captured yet._"
    excerpt = ""
    if record.answer_excerpt and record.answer_excerpt != record.answer_content_markdown:
        excerpt = f"\n\n> {record.answer_excerpt}"
    author_headline = (
        f"- Author headline: {record.author_headline}\n" if record.author_headline else ""
    )
    liked_at = f"- Liked at: {record.liked_at}\n" if record.liked_at else ""

    return (
        "---\n"
        f"title: {_escape_yaml(record.question_title)}\n"
        f"answer_url: {_escape_yaml(record.answer_url)}\n"
        f"question_url: {_escape_yaml(record.question_url)}\n"
        f"question_id: {_escape_yaml(record.question_id)}\n"
        f"answer_id: {_escape_yaml(record.answer_id)}\n"
        f"author_name: {_escape_yaml(record.author_name)}\n"
        f"vote_count: {record.vote_count if record.vote_count is not None else 'null'}\n"
        f"comment_count: {record.comment_count if record.comment_count is not None else 'null'}\n"
        f"answer_created_at: {_escape_yaml(record.answer_created_at)}\n"
        f"answer_updated_at: {_escape_yaml(record.answer_updated_at)}\n"
        f"captured_at: {_escape_yaml(record.captured_at)}\n"
        f"liked_at: {_escape_yaml(record.liked_at) if record.liked_at else 'null'}\n"
        "tags:\n"
        f"{_markdown_tags(record.tags)}\n"
        "---\n\n"
        f"- Author: {record.author_name or ''}\n"
        f"{author_headline}"
        f"- Question: [{record.question_url}]({record.question_url})\n"
        f"- Answer: [{record.answer_url}]({record.answer_url})\n"
        f"{liked_at}"
        f"- Vote count: {record.vote_count if record.vote_count is not None else ''}\n"
        f"- Comment count: {record.comment_count if record.comment_count is not None else ''}\n"
        f"{excerpt}\n\n"
        "## Answer\n\n"
        f"{body}\n"
    )


def write_markdown(
    records: list[ProcessedAnswer],
    settings: Settings,
    *,
    output_dir: Path | None = None,
    clean: bool = False,
) -> tuple[Path, list[Path]]:
    markdown_dir = output_dir or settings.markdown_dir
    markdown_dir.mkdir(parents=True, exist_ok=True)
    answer_dir = markdown_dir / "answers"
    answer_dir.mkdir(parents=True, exist_ok=True)
    if clean:
        for old_file in answer_dir.glob("*.md"):
            if old_file.is_file():
                old_file.unlink()

    markdown_files: list[Path] = []
    index_lines = [
        "# Zhihu liked answers",
        "",
        f"Generated at: {_now_iso()}",
        "",
    ]
    used_filenames: set[str] = set()
    export_records = _sort_by_liked_order(records)
    filename_width = max(3, len(str(len(export_records))))

    for index, record in enumerate(export_records, start=1):
        file_path = answer_dir / _unique_markdown_filename(
            record,
            used_filenames,
            sequence_number=index,
            width=filename_width,
        )
        file_path.write_text(_record_markdown(record), encoding="utf-8")
        markdown_files.append(file_path)
        relative_path = file_path.relative_to(markdown_dir).as_posix()
        title = _markdown_link_label(record.question_title)
        index_lines.append(f"- [{title}](<{relative_path}>)")

    index_path = markdown_dir / "liked_answers.md"
    index_path.write_text("\n".join(index_lines) + "\n", encoding="utf-8")
    return index_path, markdown_files


def load_processed_answers(path: Path) -> list[ProcessedAnswer]:
    payload = _load_probe(path)
    records = payload.get("records")
    if not isinstance(records, list):
        raise ValueError(f"Processed JSON does not contain a records list: {path}")

    processed_records: list[ProcessedAnswer] = []
    for index, item in enumerate(records, start=1):
        if not isinstance(item, dict):
            continue

        answer_url = str(item.get("answer_url") or "").strip()
        ids = _answer_ids(answer_url) if answer_url else None
        question_id = str(item.get("question_id") or (ids[0] if ids else "")).strip()
        answer_id = str(item.get("answer_id") or (ids[1] if ids else "")).strip()
        question_url = str(item.get("question_url") or "").strip()
        if not question_url and question_id:
            question_url = f"https://www.zhihu.com/question/{question_id}"

        if not answer_url or not answer_id:
            raise ValueError(f"Processed record #{index} is missing answer_url or answer_id.")

        raw_tags = item.get("tags")
        tags = [str(tag) for tag in raw_tags] if isinstance(raw_tags, list) else [
            "zhihu",
            "liked-answer",
        ]
        raw_paths = item.get("raw_snapshot_paths")
        raw_snapshot_paths = (
            [str(path) for path in raw_paths if path]
            if isinstance(raw_paths, list)
            else []
        )
        raw_comments = item.get("top_comments")
        top_comments = (
            [comment for comment in raw_comments if isinstance(comment, dict)]
            if isinstance(raw_comments, list)
            else []
        )

        processed_records.append(
            ProcessedAnswer(
                question_title=str(item.get("question_title") or f"Zhihu answer {answer_id}"),
                question_url=question_url,
                answer_url=answer_url,
                question_id=question_id,
                answer_id=answer_id,
                content_hash=str(item.get("content_hash") or _content_hash(answer_url)),
                author_name=item.get("author_name"),
                author_url=item.get("author_url"),
                vote_count=item.get("vote_count"),
                comment_count=item.get("comment_count"),
                answer_created_at=item.get("answer_created_at"),
                answer_updated_at=item.get("answer_updated_at"),
                captured_at=item.get("captured_at"),
                source_profile_url=item.get("source_profile_url"),
                raw_snapshot_paths=raw_snapshot_paths,
                tags=tags,
                answer_excerpt=item.get("answer_excerpt"),
                answer_content_markdown=item.get("answer_content_markdown"),
                liked_at=item.get("liked_at"),
                author_headline=item.get("author_headline"),
                top_comments=top_comments,
            )
        )
    return processed_records


def export_markdown_from_processed(
    settings: Settings,
    *,
    input_path: Path | None = None,
    output_dir: Path | None = None,
    clean: bool = False,
) -> MarkdownExportResult:
    source_path = input_path or settings.processed_data_dir / "liked_answers.json"
    if not source_path.exists():
        raise FileNotFoundError(
            "No processed JSON found. Run `zhihu-capture process` before `zhihu-capture export`."
        )

    records = load_processed_answers(source_path)
    markdown_index_path, markdown_files = write_markdown(
        records,
        settings,
        output_dir=output_dir,
        clean=clean,
    )
    return MarkdownExportResult(
        input_path=source_path,
        markdown_index_path=markdown_index_path,
        markdown_files=markdown_files,
        record_count=len(records),
    )


def process_probes(
    settings: Settings,
    *,
    input_path: Path | None = None,
    all_probes: bool = False,
    export_markdown: bool = False,
) -> ProcessResult:
    probe_paths = discover_probe_files(
        settings,
        all_probes=all_probes,
        input_path=input_path,
        profile_only=input_path is None,
    )
    if not probe_paths:
        raise FileNotFoundError(
            "No probe JSON files found. Run `zhihu-capture probe` before `zhihu-capture process`."
        )

    records, duplicate_count = build_processed_answers(probe_paths, settings=settings)
    processed_path = write_processed_json(records, settings)
    markdown_index_path: Path | None = None
    markdown_files: list[Path] = []
    if export_markdown:
        markdown_index_path, markdown_files = write_markdown(records, settings)

    return ProcessResult(
        processed_path=processed_path,
        markdown_index_path=markdown_index_path,
        markdown_files=markdown_files,
        source_files=probe_paths,
        record_count=len(records),
        duplicate_count=duplicate_count,
    )
