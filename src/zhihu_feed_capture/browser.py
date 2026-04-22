from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from zhihu_feed_capture.config import Settings


ANSWER_URL_RE = re.compile(r"https://www\.zhihu\.com/question/\d+/answer/\d+")
QUESTION_URL_RE = re.compile(r"https://www\.zhihu\.com/question/\d+")
ZHUANLAN_URL_RE = re.compile(r"https://zhuanlan\.zhihu\.com/p/\d+")
CONTENT_URL_RES = (ANSWER_URL_RE, QUESTION_URL_RE, ZHUANLAN_URL_RE)
ACTIVITY_API_RE = re.compile(r"https://www\.zhihu\.com/api/v3/moments/[^/]+/activities")
SLOW_SCROLL_BEFORE = datetime(2015, 5, 12)
LIKED_AT_LOWER_BOUND = datetime(2011, 1, 26, 0, 0)
NORMAL_STABLE_ROUNDS = 3
SLOW_STABLE_ROUNDS = 5
SLOW_SCROLL_WAIT_MS = 5000
GLOBAL_NAV_PATHS = {
    "",
    "/",
    "/follow",
    "/hot",
    "/column-square",
    "/ring-feeds",
    "/consult",
    "/education/learning",
    "/creator",
}
PROFILE_NAV_SUFFIXES = {
    "",
    "/answers",
    "/zvideos",
    "/asks",
    "/posts",
    "/columns",
    "/pins",
    "/collections",
    "/lineComments",
    "/following",
}


@dataclass(frozen=True)
class LoginResult:
    auth_state_path: Path
    final_url: str
    title: str


@dataclass(frozen=True)
class ProbeResult:
    summary_path: Path
    html_path: Path
    screenshot_path: Path
    final_url: str
    title: str
    link_count: int
    answer_link_count: int
    card_count: int
    auth_state_used: bool


@dataclass(frozen=True)
class EnrichResult:
    detail_paths: list[Path]
    empty_detail_paths: list[Path]
    skipped_answer_ids: list[str]
    failed_answers: list[dict[str, str]]
    input_path: Path
    total_candidates: int
    auth_state_used: bool


def _now_stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _datetime_to_ms(value: datetime) -> float:
    return value.timestamp() * 1000


def _ms_to_iso(value: float | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value / 1000).isoformat(sep=" ", timespec="seconds")


def _timestamp_ms(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        timestamp = float(value)
        return timestamp if timestamp > 10_000_000_000 else timestamp * 1000
    if isinstance(value, str):
        raw_value = value.strip()
        if not raw_value:
            return None
        if raw_value.isdigit():
            return _timestamp_ms(int(raw_value))
        try:
            return datetime.fromisoformat(raw_value.replace("Z", "+00:00")).timestamp() * 1000
        except ValueError:
            return None
    return None


def _activity_created_ms(activity: dict[str, Any]) -> float | None:
    return _timestamp_ms(
        activity.get("created_time")
        or activity.get("created_at")
        or activity.get("time")
    )


def _activity_answer_created_ms(activity: dict[str, Any]) -> float | None:
    target = activity.get("target")
    if not isinstance(target, dict):
        return None
    if str(target.get("type", "")).lower() != "answer":
        return None
    return _timestamp_ms(
        target.get("created_time")
        or target.get("created_at")
        or target.get("date_created")
    )


def _oldest_activity_ms(activity_pages: list[dict[str, Any]]) -> float | None:
    created_values: list[float] = []
    for page in activity_pages:
        payload = page.get("json")
        if not isinstance(payload, dict):
            continue
        items = payload.get("data")
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            created_ms = _activity_created_ms(item)
            if created_ms is not None:
                created_values.append(created_ms)
    return min(created_values) if created_values else None


def _oldest_activity_answer_created_ms(activity_pages: list[dict[str, Any]]) -> float | None:
    created_values: list[float] = []
    for page in activity_pages:
        payload = page.get("json")
        if not isinstance(payload, dict):
            continue
        items = payload.get("data")
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            created_ms = _activity_answer_created_ms(item)
            if created_ms is not None:
                created_values.append(created_ms)
    return min(created_values) if created_values else None


def _oldest_ms(*values: float | None) -> float | None:
    present = [value for value in values if value is not None]
    return min(present) if present else None


def _json_default(value: Any) -> str:
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _page_height(page: Any) -> int | None:
    try:
        return int(
            page.evaluate(
                """() => Math.max(
                    document.body?.scrollHeight || 0,
                    document.documentElement?.scrollHeight || 0
                )"""
            )
        )
    except Exception:
        return None


def _save_screenshot(page: Any, path: Path, *, max_full_page_height: int = 60_000) -> str | None:
    """Save a screenshot without letting very tall pages kill the whole probe."""
    page_height = _page_height(page)
    full_page = page_height is not None and page_height <= max_full_page_height
    try:
        page.screenshot(path=str(path), full_page=full_page)
        return None
    except Exception as exc:
        try:
            page.screenshot(path=str(path), full_page=False)
            return f"Full-page screenshot failed; saved viewport screenshot instead: {exc}"
        except Exception as viewport_exc:
            return f"Screenshot skipped: {viewport_exc}"


def _load_playwright():
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Run: python -m pip install -r requirements.txt"
        ) from exc

    return sync_playwright, PlaywrightError, PlaywrightTimeoutError


def _raise_with_playwright_hint(exc: Exception) -> None:
    message = str(exc)
    if "Executable doesn't exist" in message or "playwright install" in message:
        raise RuntimeError(
            "Playwright Chromium is not installed. Run: python -m playwright install chromium"
        ) from exc
    raise exc


def _load_json_file(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON file: {path}") from exc
    return value if isinstance(value, dict) else {}


def _existing_detail_for_answer(detail_dir: Path, answer_id: str) -> Path | None:
    matches = sorted(
        detail_dir.glob(f"answer-{answer_id}-*.json"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for match in matches:
        detail = _load_json_file(match)
        if _detail_has_usable_content(detail):
            return match
    return None


def _detail_has_usable_content(detail: dict[str, Any]) -> bool:
    if detail.get("answer_content_markdown"):
        return True
    if detail.get("question_title"):
        return True
    if detail.get("author_name"):
        return True
    comments = detail.get("top_comments")
    return isinstance(comments, list) and bool(comments)


def _new_context(browser: Any, settings: Settings, *, auth_state: bool = True) -> Any:
    kwargs: dict[str, Any] = {
        "locale": "zh-CN",
        "timezone_id": "Asia/Shanghai",
        "viewport": {"width": 1440, "height": 1200},
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/145.0.0.0 Safari/537.36"
        ),
    }
    if auth_state and settings.auth_state_path.exists():
        kwargs["storage_state"] = str(settings.auth_state_path)
    return browser.new_context(**kwargs)


def _is_content_link(href: str) -> bool:
    return any(pattern.search(href) for pattern in CONTENT_URL_RES)


def _is_activity_api_url(url: str) -> bool:
    return bool(ACTIVITY_API_RE.search(url))


def _is_profile_nav_link(href: str, profile_url: str) -> bool:
    parsed_href = urlparse(href)
    parsed_profile = urlparse(profile_url)
    if parsed_href.netloc != parsed_profile.netloc:
        return False

    profile_path = parsed_profile.path.rstrip("/")
    href_path = parsed_href.path.rstrip("/")
    if not href_path.startswith(profile_path):
        return False

    suffix = href_path.removeprefix(profile_path)
    return suffix in PROFILE_NAV_SUFFIXES


def _is_noise_link(link: dict[str, Any], settings: Settings) -> bool:
    href = str(link.get("href", "")).strip()
    text = str(link.get("text", "")).strip()
    if not href or href.startswith(("javascript:", "mailto:", "tel:")):
        return True

    parsed = urlparse(href)
    if parsed.netloc == "zhida.zhihu.com":
        return True
    if parsed.netloc == "www.zhihu.com" and parsed.path.rstrip("/") in GLOBAL_NAV_PATHS:
        return True
    if _is_profile_nav_link(href, settings.profile_url):
        return True

    return not text and not _is_content_link(href)


def _dedupe_links(links: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    unique_links: list[dict[str, Any]] = []
    for link in links:
        href = str(link.get("href", "")).strip()
        if not href or href in seen:
            continue
        seen.add(href)
        unique_links.append(link)
    return unique_links


def save_login_state(
    settings: Settings,
    *,
    start_url: str | None = None,
    timeout_ms: int = 120_000,
) -> LoginResult:
    """Open a headed browser so the user can log in and persist storage state."""
    sync_playwright, _, _ = _load_playwright()
    settings.auth_state_path.parent.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=False)
            context = _new_context(browser, settings, auth_state=True)
            page = context.new_page()
            page.goto(
                start_url or settings.home_url,
                wait_until="domcontentloaded",
                timeout=timeout_ms,
            )

            print("A browser window is open. Log in to Zhihu there, then return here.")
            input("Press Enter after the Zhihu page shows your logged-in account...")

            context.storage_state(path=str(settings.auth_state_path))
            result = LoginResult(
                auth_state_path=settings.auth_state_path,
                final_url=page.url,
                title=page.title(),
            )
            context.close()
            browser.close()
            return result
        except Exception as exc:  # pragma: no cover - depends on local browser installation
            _raise_with_playwright_hint(exc)
            raise


def run_profile_probe(
    settings: Settings,
    *,
    start_url: str | None = None,
    scrolls: int = 500,
    wait_ms: int = 2200,
    headless: bool = True,
    timeout_ms: int = 45_000,
    until_end: bool = False,
) -> ProbeResult:
    """Open the Zhihu profile feed, scroll it, and save raw probe artifacts."""
    sync_playwright, _, PlaywrightTimeoutError = _load_playwright()
    probe_dir = settings.raw_data_dir / "probes"
    probe_dir.mkdir(parents=True, exist_ok=True)

    stamp = _now_stamp()
    html_path = probe_dir / f"profile-probe-{stamp}.html"
    screenshot_path = probe_dir / f"profile-probe-{stamp}.png"
    summary_path = probe_dir / f"profile-probe-{stamp}.json"
    auth_state_used = settings.auth_state_path.exists()
    network_samples: list[dict[str, Any]] = []
    activity_pages: list[dict[str, Any]] = []
    target_url = start_url or settings.profile_url

    with sync_playwright() as playwright:
        browser = None
        context = None
        try:
            browser = playwright.chromium.launch(headless=headless)
            context = _new_context(browser, settings, auth_state=True)
            page = context.new_page()

            def on_response(response: Any) -> None:
                request = response.request
                if request.resource_type not in {"xhr", "fetch"}:
                    return
                if response.status == 200 and _is_activity_api_url(response.url):
                    try:
                        activity_pages.append(
                            {
                                "url": response.url,
                                "status": response.status,
                                "json": response.json(),
                            }
                        )
                    except Exception:
                        pass
                if len(network_samples) >= 200:
                    return
                network_samples.append(
                    {
                        "status": response.status,
                        "method": request.method,
                        "resource_type": request.resource_type,
                        "url": response.url,
                    }
                )

            page.on("response", on_response)
            page.goto(
                target_url,
                wait_until="domcontentloaded",
                timeout=timeout_ms,
            )
            try:
                page.wait_for_load_state("networkidle", timeout=timeout_ms)
            except PlaywrightTimeoutError:
                pass

            slow_scroll_threshold_ms = _datetime_to_ms(SLOW_SCROLL_BEFORE)
            liked_at_lower_bound_ms = _datetime_to_ms(LIKED_AT_LOWER_BOUND)
            stable_rounds = 0
            last_answer_count = -1
            max_scrolls = max(0, scrolls)
            stop_reason = "max_scrolls"
            scroll_attempts = 0
            for _ in range(max_scrolls):
                scroll_attempts += 1
                oldest_liked_at_ms = _oldest_activity_ms(activity_pages)
                dom_liked_at_metrics = page.evaluate(
                    """() => {
                        const values = Array.from(document.querySelectorAll(".List-item"))
                            .map((item) => {
                                const metaTitle = item.querySelector(".ActivityItem-metaTitle");
                                const title = (metaTitle?.innerText || metaTitle?.textContent || "")
                                    .replace(/\\s+/g, " ")
                                    .trim();
                                if (!/赞同了回答/.test(title)) return null;
                                const meta = item.querySelector(".ActivityItem-meta");
                                const spans = Array.from(meta?.querySelectorAll("span") || []);
                                const timeText = spans
                                    .map((span) => (span.innerText || span.textContent || "").trim())
                                    .find((text) => /^\\d{4}[-/]\\d{1,2}[-/]\\d{1,2}/.test(text));
                                if (!timeText) return null;
                                const parsed = Date.parse(timeText.replace(/-/g, "/"));
                                return Number.isFinite(parsed) ? parsed : null;
                            })
                            .filter((value) => value !== null);
                        return { oldestLikedAtMs: values.length ? Math.min(...values) : null };
                    }"""
                )
                oldest_liked_at_ms = _oldest_ms(
                    oldest_liked_at_ms,
                    dom_liked_at_metrics.get("oldestLikedAtMs"),
                )
                lower_bound_reached = (
                    oldest_liked_at_ms is not None
                    and oldest_liked_at_ms <= liked_at_lower_bound_ms
                )
                if lower_bound_reached:
                    stop_reason = "liked_at_lower_bound"
                    break

                in_slow_history = (
                    oldest_liked_at_ms is not None
                    and oldest_liked_at_ms < slow_scroll_threshold_ms
                )
                current_wait_ms = SLOW_SCROLL_WAIT_MS if in_slow_history else wait_ms

                page.mouse.wheel(0, 2400)
                page.wait_for_timeout(current_wait_ms)
                try:
                    page.wait_for_load_state("networkidle", timeout=max(current_wait_ms, 1000))
                except PlaywrightTimeoutError:
                    pass
                if not until_end:
                    continue

                oldest_liked_at_ms = _oldest_activity_ms(activity_pages)
                metrics = page.evaluate(
                    """() => {
                        const answerCount = Array.from(document.querySelectorAll("a"))
                            .filter((a) => /\\/question\\/\\d+\\/answer\\/\\d+/.test(a.href))
                            .length;
                        const likedAtValues = Array.from(document.querySelectorAll(".List-item"))
                            .map((item) => {
                                const metaTitle = item.querySelector(".ActivityItem-metaTitle");
                                const title = (metaTitle?.innerText || metaTitle?.textContent || "")
                                    .replace(/\\s+/g, " ")
                                    .trim();
                                if (!/赞同了回答/.test(title)) return null;
                                const meta = item.querySelector(".ActivityItem-meta");
                                const spans = Array.from(meta?.querySelectorAll("span") || []);
                                const timeText = spans
                                    .map((span) => (span.innerText || span.textContent || "").trim())
                                    .find((text) => /^\\d{4}[-/]\\d{1,2}[-/]\\d{1,2}/.test(text));
                                if (!timeText) return null;
                                const parsed = Date.parse(timeText.replace(/-/g, "/"));
                                return Number.isFinite(parsed) ? parsed : null;
                            })
                            .filter((value) => value !== null);
                        return {
                            answerCount,
                            oldestLikedAtMs: likedAtValues.length
                                ? Math.min(...likedAtValues)
                                : null,
                            atBottom: window.innerHeight + window.scrollY
                                >= document.documentElement.scrollHeight - 16
                        };
                    }"""
                )
                oldest_liked_at_ms = _oldest_ms(
                    oldest_liked_at_ms,
                    metrics.get("oldestLikedAtMs"),
                )
                current_answer_count = int(metrics["answerCount"])
                if current_answer_count <= last_answer_count:
                    stable_rounds += 1
                else:
                    stable_rounds = 0
                    last_answer_count = current_answer_count
                lower_bound_reached = (
                    oldest_liked_at_ms is not None
                    and oldest_liked_at_ms <= liked_at_lower_bound_ms
                )
                if lower_bound_reached:
                    stop_reason = "liked_at_lower_bound"
                    break

            links = page.locator("a").evaluate_all(
                """elements => elements
                    .map((a) => ({
                        text: (a.innerText || a.textContent || "")
                            .replace(/\\s+/g, " ")
                            .trim()
                            .slice(0, 160),
                        href: a.href || ""
                    }))
                    .filter((item) => item.href)"""
            )
            content_links = _dedupe_links(
                [
                    link
                    for link in links
                    if _is_content_link(str(link.get("href", "")))
                    and not _is_noise_link(link, settings)
                ]
            )
            answer_links = [
                link for link in content_links if ANSWER_URL_RE.search(str(link.get("href", "")))
            ]
            question_links = [
                link for link in content_links if QUESTION_URL_RE.search(str(link.get("href", "")))
            ]
            card_count = page.evaluate(
                """() => document.querySelectorAll(
                    "article, .Card, [class*='Feed'], [data-za-detail-view-path-module]"
                ).length"""
            )

            result = ProbeResult(
                summary_path=summary_path,
                html_path=html_path,
                screenshot_path=screenshot_path,
                final_url=page.url,
                title=page.title(),
                link_count=len(content_links),
                answer_link_count=len(answer_links),
                card_count=int(card_count),
                auth_state_used=auth_state_used,
            )
            summary = {
                **asdict(result),
                "captured_at": datetime.now().isoformat(timespec="seconds"),
                "start_url": target_url,
                "scrolls": scrolls,
                "scroll_attempts": scroll_attempts,
                "stop_reason": stop_reason,
                "oldest_liked_at_loaded": _ms_to_iso(_oldest_activity_ms(activity_pages)),
                "oldest_answer_created_at_loaded": _ms_to_iso(
                    _oldest_activity_answer_created_ms(activity_pages)
                ),
                "wait_ms": wait_ms,
                "until_end": until_end,
                "scroll_stop_policy": {
                    "normal_wait_ms": wait_ms,
                    "normal_stable_rounds": NORMAL_STABLE_ROUNDS,
                    "slow_before": SLOW_SCROLL_BEFORE.date().isoformat(),
                    "slow_wait_ms": SLOW_SCROLL_WAIT_MS,
                    "slow_stable_rounds": SLOW_STABLE_ROUNDS,
                    "liked_at_lower_bound": LIKED_AT_LOWER_BOUND.isoformat(
                        sep=" ",
                        timespec="minutes",
                    ),
                },
                "raw_link_count": len(links),
                "ignored_link_count": len(links) - len(content_links),
                "links": content_links,
                "answer_links": answer_links,
                "question_links": question_links[:200],
                "network_samples": network_samples,
                "activity_pages": activity_pages,
            }

            html_path.write_text(page.content(), encoding="utf-8")
            summary_path.write_text(
                json.dumps(summary, ensure_ascii=False, indent=2, default=_json_default),
                encoding="utf-8",
            )
            screenshot_warning = _save_screenshot(page, screenshot_path)
            if screenshot_warning:
                summary["screenshot_warning"] = screenshot_warning
            summary_path.write_text(
                json.dumps(summary, ensure_ascii=False, indent=2, default=_json_default),
                encoding="utf-8",
            )

            return result
        except Exception as exc:  # pragma: no cover - depends on live website/browser
            _raise_with_playwright_hint(exc)
            raise
        finally:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass


run_home_probe = run_profile_probe


def _answer_candidates(input_path: Path) -> list[dict[str, str]]:
    payload = _load_json_file(input_path)
    records = payload.get("records")
    if not isinstance(records, list):
        raise ValueError(f"Processed file does not contain a records list: {input_path}")

    candidates: list[dict[str, str]] = []
    seen: set[str] = set()
    for record in records:
        if not isinstance(record, dict):
            continue
        answer_url = str(record.get("answer_url") or "").strip()
        answer_id = str(record.get("answer_id") or "").strip()
        if not answer_url or not answer_id or answer_id in seen:
            continue
        seen.add(answer_id)
        candidates.append(
            {
                "answer_url": answer_url,
                "answer_id": answer_id,
                "question_id": str(record.get("question_id") or "").strip(),
            }
        )
    return candidates


def _click_expand_buttons(page: Any) -> None:
    page.evaluate(
        """() => {
            const patterns = [
                /\\u9605\\u8bfb\\u5168\\u6587/,
                /\\u663e\\u793a\\u5168\\u90e8/,
                /\\u5c55\\u5f00/,
                /\\u67e5\\u770b\\u5168\\u90e8/
            ];
            const elements = Array.from(document.querySelectorAll("button, a"));
            for (const element of elements) {
                const text = (element.innerText || element.textContent || "").replace(/\\s+/g, " ");
                if (patterns.some((pattern) => pattern.test(text))) {
                    element.click();
                }
            }
        }"""
    )


def _open_comments(page: Any) -> None:
    page.evaluate(
        """() => {
            const elements = Array.from(document.querySelectorAll("button, a"));
            const target = elements.find((element) => {
                const text = (element.innerText || element.textContent || "").replace(/\\s+/g, " ");
                return /\\u8bc4\\u8bba/.test(text);
            });
            if (target) {
                target.click();
            }
        }"""
    )


def _extract_answer_detail(
    page: Any,
    answer_id: str,
    answer_url: str,
) -> dict[str, Any]:
    return page.evaluate(
        """({ answerId, answerUrl }) => {
            const compact = (value) => (value || "").replace(/\\s+/g, " ").trim();
            const text = (element) => compact(
                element ? element.innerText || element.textContent : ""
            );
            const attr = (element, name) => element ? element.getAttribute(name) || "" : "";
            const escapeLabel = (value) => compact(value).replace(/\\\\/g, "\\\\\\\\")
                .replace(/\\[/g, "\\\\[").replace(/\\]/g, "\\\\]");
            const normalizeUrl = (value) => {
                const raw = compact(value);
                if (!raw || raw.startsWith("data:")) return "";
                if (raw.startsWith("//")) return `https:${raw}`;
                try {
                    return new URL(raw, location.href).href;
                } catch {
                    return raw;
                }
            };
            const imageUrl = (element) => {
                const direct = [
                    "data-original",
                    "data-actualsrc",
                    "data-src",
                    "src"
                ].map((name) => attr(element, name)).find((value) => compact(value));
                if (direct) return normalizeUrl(direct);
                const srcset = attr(element, "srcset") || attr(element, "data-srcset");
                if (!srcset) return "";
                return normalizeUrl(srcset.split(",", 1)[0].trim().split(/\\s+/, 1)[0]);
            };
            const imageKey = (url) => {
                try {
                    const parsed = new URL(url, location.href);
                    return `${parsed.hostname.toLowerCase()}${parsed.pathname}`;
                } catch {
                    return (url || "").split("?", 1)[0];
                }
            };
            const normalizeMarkdown = (value) => value
                .replace(/\\r/g, "")
                .replace(/[ \\t]+\\n/g, "\\n")
                .replace(/\\n[ \\t]+/g, "\\n")
                .replace(/[ \\t]{2,}/g, " ")
                .replace(/\\n{3,}/g, "\\n\\n")
                .trim();
            const seenImageKeys = new Set();
            const markdownFromNode = (node) => {
                if (!node) return "";
                if (node.nodeType === Node.TEXT_NODE) return node.textContent || "";
                if (node.nodeType !== Node.ELEMENT_NODE) return "";

                const tag = node.tagName.toLowerCase();
                if (["script", "style"].includes(tag)) return "";
                if (tag === "br") return "\\n";
                if (tag === "img") {
                    const url = imageUrl(node);
                    if (!url) return "";
                    const key = imageKey(url);
                    if (seenImageKeys.has(key)) return "";
                    seenImageKeys.add(key);
                    return `\\n\\n![${escapeLabel(attr(node, "alt"))}](${url})\\n\\n`;
                }

                const children = Array.from(node.childNodes).map(markdownFromNode).join("");
                if (tag === "a") {
                    const href = normalizeUrl(attr(node, "href"));
                    const label = compact(children);
                    return href && label && href !== label
                        ? `[${escapeLabel(label)}](${href})`
                        : label;
                }
                if (["strong", "b"].includes(tag)) {
                    const value = compact(children);
                    return value ? `**${value}**` : "";
                }
                if (["em", "i"].includes(tag)) {
                    const value = compact(children);
                    return value ? `*${value}*` : "";
                }
                if (tag === "code") {
                    const value = children.trim();
                    return value ? "`" + value + "`" : "";
                }
                if (tag === "li") {
                    const value = children.trim();
                    return value ? `\\n- ${value}\\n` : "";
                }
                if ([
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
                    "p",
                    "pre",
                    "section",
                    "tr"
                ].includes(tag)) {
                    const value = children.trim();
                    return value ? `\\n\\n${value}\\n\\n` : "";
                }
                return children;
            };
            const markdown = (element) => normalizeMarkdown(markdownFromNode(element));
            const meta = (name) => {
                const element = document.querySelector(
                    `meta[itemprop="${name}"], ` +
                    `meta[name="${name}"], meta[property="${name}"]`
                );
                return compact(attr(element, "content"));
            };
            const parseCount = (value) => {
                const raw = compact(value);
                if (!raw) return null;
                const match = raw.match(/([0-9]+(?:\\.[0-9]+)?)/);
                if (!match) return null;
                let count = Number(match[1]);
                if (/\\u4e07/.test(raw)) count *= 10000;
                return Number.isFinite(count) ? Math.round(count) : null;
            };
            const first = (root, selectors) => {
                for (const selector of selectors) {
                    const element = root.querySelector(selector);
                    if (element) return element;
                }
                return null;
            };
            const all = (root, selectors) => selectors.flatMap(
                (selector) => Array.from(root.querySelectorAll(selector))
            );

            const answerRoot =
                document.querySelector(`[name="${answerId}"]`)?.closest(
                    ".AnswerItem, .ContentItem, article"
                ) ||
                document.querySelector(".AnswerItem, .ContentItem, article") ||
                document.body;

            const contentElement = first(answerRoot, [
                "span[itemprop='text']",
                ".RichContent-inner",
                ".RichText",
                ".QuestionAnswer-content",
                ".ContentItem-content"
            ]);
            const authorElement = first(answerRoot, [
                ".AuthorInfo-name a",
                ".AuthorInfo-name",
                ".UserLink-link",
                "[itemprop='author']"
            ]);
            const authorUrl = attr(authorElement, "href");
            const headlineElement = first(answerRoot, [
                ".AuthorInfo-detail",
                ".AuthorInfo-badgeText",
                ".AuthorInfo-headline"
            ]);
            const voteElement = first(answerRoot, [
                "meta[itemprop='upvoteCount']",
                ".VoteButton--up",
                ".VoteButton"
            ]);
            const commentElement = first(answerRoot, [
                "meta[itemprop='commentCount']",
                ".ContentItem-action",
                "button"
            ]);
            const questionTitle =
                text(document.querySelector("h1.QuestionHeader-title")) ||
                meta("name") ||
                compact(document.title.replace(/ - \\u77e5\\u4e4e$/, ""));

            const comments = all(document, [
                ".CommentItem",
                ".NestComment",
                "[class*='CommentItem']"
            ]).map((comment) => {
                const author = first(comment, [
                    ".UserLink-link",
                    ".CommentItemV2-meta a",
                    ".CommentItem-meta a",
                    "a"
                ]);
                const content = first(comment, [
                    ".CommentContent",
                    ".CommentItemV2-content",
                    ".RichText",
                    "[class*='content']"
                ]);
                const vote = first(comment, [
                    ".CommentItemV2-likeBtn",
                    ".CommentItem-like",
                    "[class*='like']"
                ]);
                return {
                    author_name: text(author) || null,
                    author_url: attr(author, "href") || null,
                    content: text(content) || text(comment),
                    vote_count: parseCount(text(vote)),
                    created_at: text(first(comment, [
                        "time",
                        "[class*='time']",
                        "[class*='date']"
                    ])) || null,
                    url: attr(first(comment, ["a[href*='comment']"]), "href") || null
                };
            }).filter((comment) => comment.content);

            const topComments = Array.from(
                new Map(comments.map((comment) => [comment.content, comment])).values()
            ).sort((left, right) => (right.vote_count || 0) - (left.vote_count || 0));

            return {
                answer_id: answerId,
                answer_url: answerUrl,
                question_title: questionTitle || null,
                author_name: text(authorElement) || meta("author") || null,
                author_url: authorUrl || null,
                author_headline: text(headlineElement) || null,
                vote_count: parseCount(attr(voteElement, "content") || text(voteElement)),
                comment_count: parseCount(meta("commentCount") || text(commentElement)),
                answer_created_at: meta("dateCreated") || null,
                answer_updated_at: meta("dateModified") || null,
                answer_content_markdown: markdown(contentElement) || null,
                answer_excerpt: text(contentElement).slice(0, 360) || null,
                top_comments: topComments
            };
        }""",
        {"answerId": answer_id, "answerUrl": answer_url},
    )


def enrich_answer_details(
    settings: Settings,
    *,
    input_path: Path | None = None,
    limit: int | None = None,
    wait_ms: int = 1500,
    headless: bool = True,
    timeout_ms: int = 45_000,
    skip_existing: bool = True,
    top_comments: int = 0,
) -> EnrichResult:
    """Visit answer detail pages and save enriched raw answer snapshots."""
    sync_playwright, PlaywrightError, PlaywrightTimeoutError = _load_playwright()
    comment_limit = max(0, top_comments)
    detail_dir = settings.raw_data_dir / "answers"
    detail_dir.mkdir(parents=True, exist_ok=True)

    source_path = input_path or settings.processed_data_dir / "liked_answers.json"
    candidates = _answer_candidates(source_path)
    if limit is not None:
        candidates = candidates[: max(0, limit)]

    detail_paths: list[Path] = []
    empty_detail_paths: list[Path] = []
    skipped_answer_ids: list[str] = []
    failed_answers: list[dict[str, str]] = []
    auth_state_used = settings.auth_state_path.exists()

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=headless)
            context = _new_context(browser, settings, auth_state=True)
            page = context.new_page()

            for candidate in candidates:
                answer_id = candidate["answer_id"]
                existing = _existing_detail_for_answer(detail_dir, answer_id)
                if skip_existing and existing is not None:
                    skipped_answer_ids.append(answer_id)
                    continue

                answer_url = candidate["answer_url"]
                stamp = _now_stamp()
                json_path = detail_dir / f"answer-{answer_id}-{stamp}.json"
                html_path = detail_dir / f"answer-{answer_id}-{stamp}.html"
                screenshot_path = detail_dir / f"answer-{answer_id}-{stamp}.png"

                try:
                    page.goto(answer_url, wait_until="domcontentloaded", timeout=timeout_ms)
                    try:
                        page.wait_for_load_state("networkidle", timeout=timeout_ms)
                    except PlaywrightTimeoutError:
                        pass
                    page.wait_for_timeout(wait_ms)
                    _click_expand_buttons(page)
                    page.wait_for_timeout(max(300, wait_ms // 2))
                    if comment_limit > 0:
                        _open_comments(page)
                        page.wait_for_timeout(wait_ms)
                        page.mouse.wheel(0, 1200)
                        page.wait_for_timeout(max(300, wait_ms // 2))

                    detail = _extract_answer_detail(page, answer_id, answer_url)
                    detail["top_comments"] = detail.get("top_comments", [])[:comment_limit]
                    usable = _detail_has_usable_content(detail)
                    detail.update(
                        {
                            "question_id": candidate.get("question_id"),
                            "captured_at": datetime.now().isoformat(timespec="seconds"),
                            "final_url": page.url,
                            "title": page.title(),
                            "html_path": str(html_path),
                            "screenshot_path": str(screenshot_path),
                            "summary_path": str(json_path),
                            "auth_state_used": auth_state_used,
                            "usable": usable,
                        }
                    )
                    if not usable:
                        detail["warning"] = "No answer detail content was detected on the page."

                    html_path.write_text(page.content(), encoding="utf-8")
                    screenshot_warning = _save_screenshot(page, screenshot_path)
                    if screenshot_warning:
                        detail["screenshot_warning"] = screenshot_warning
                    json_path.write_text(
                        json.dumps(detail, ensure_ascii=False, indent=2, default=_json_default),
                        encoding="utf-8",
                    )
                    detail_paths.append(json_path)
                    if not usable:
                        empty_detail_paths.append(json_path)
                except PlaywrightError as exc:
                    failed_answers.append(
                        {
                            "answer_id": answer_id,
                            "answer_url": answer_url,
                            "error": str(exc),
                        }
                    )

            context.close()
            browser.close()
        except Exception as exc:  # pragma: no cover - depends on live website/browser
            _raise_with_playwright_hint(exc)
            raise

    return EnrichResult(
        detail_paths=detail_paths,
        empty_detail_paths=empty_detail_paths,
        skipped_answer_ids=skipped_answer_ids,
        failed_answers=failed_answers,
        input_path=source_path,
        total_candidates=len(candidates),
        auth_state_used=auth_state_used,
    )
