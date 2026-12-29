"""Two interchangeable transcription engines that write the same JSON shape
per page (see TRANSCRIPTION_PROMPT / the output schema below). Which one to
run is each project's admin's `journal_default_engine` setting (see
app/services/batch_submit.py), not hardcoded here.

Engine A: Anthropic Message Batches API — bulk, paid, 50% off standard
  pricing, results within ~an hour (max 24h), 256MB payload cap per batch.
Engine B: `claude -p` on a Pro plan — bulk, no extra API cost, counts
  against shared Pro usage limits, runs in fixed-size chunks so it can pause
  cleanly on a limit error and resume at the next page.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import anthropic
import httpx

from app.timeutil import utcnow
from app.config import get_settings
from app.services.page_image import page_jpeg, unchanged_original

TRANSCRIPTION_PROMPT = """\
Transcribe this handwritten journal page image exactly as written, preserving
line breaks. Return ONLY JSON matching this shape, nothing else:

{
  "starts_mid_sentence": <bool>,
  "ends_mid_sentence": <bool>,
  "lines": [{"n": <line number>, "text": "<transcribed line>", "new_paragraph": <bool>}],
  "uncertain": [{"line": <n>, "text": "<word or phrase>", "alts": ["<alternative>"], "reason": "<why unsure>"}],
  "awkward": [{"line": <n>, "text": "<word or phrase>", "alts": ["<alternative reading>"], "reason": "<why this seems like a possible misread>"}],
  "strikethrough": [{"line": <n>, "text": "<struck text>"}],
  "underlined": [{"line": <n>, "text": "<underlined text>"}],
  "non_english": [{"line": <n>, "text": "<span>", "lang": "<ISO 639-1 code>"}]
}

A date at the top of the page (or anywhere else on it) is not a separate
field -- transcribe it as an ordinary numbered line in "lines", exactly
like any other line of handwriting, in whatever language and format it's
actually written in. Don't parse or normalize it yourself; a later pass
reads the transcribed text and handles that. Any word or phrase in that
line you're not confident about (an unclear year digit, an ambiguous
weekday) goes in "uncertain" like anywhere else, anchored to that line's
own real line number -- never a placeholder line number for anything
that doesn't otherwise appear in "lines".

"new_paragraph" is true for the first line of a new paragraph (a visible
indent, a blank line before it, or just a clear topic shift) and false for
a line that continues the previous paragraph.

"awkward" is a *different* signal from "uncertain": list a word or phrase
here if you read it confidently from the handwriting but the resulting
sentence seems semantically odd, ungrammatical, or doesn't quite make
sense in context — that can mean a word was misread even though the
letters themselves weren't ambiguous. Leave it empty if nothing reads
strangely; don't force entries here.

List every word or phrase you are not confident about in "uncertain" — it is
far better to over-flag than to silently guess.
"""

MAX_BATCH_PAYLOAD_BYTES = 256 * 1024 * 1024
IMAGE_SIZE_OVERHEAD = 1.33  # base64 is ~33% larger than raw bytes

_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?|\n?```\s*$", re.MULTILINE)


def _parse_transcription_json(text: str) -> dict:
    """The model sometimes wraps its JSON response in a ```json ... ```
    fence despite the prompt asking for bare JSON -- strip it before
    parsing rather than trusting the instruction was followed exactly.
    """
    return json.loads(_FENCE_RE.sub("", text).strip())


def _log_parse_failure(page_id: str, raw_text: str) -> None:
    """One file per failure under the data volume, not just a log line --
    a log line gets lost in the normal flow of other output (confirmed
    live: exactly this happened once already, see CliEngine.transcribe_one),
    while a dedicated file sticks around for whoever wants to actually
    look at what the model returned.
    """
    import datetime

    out_dir = Path(get_settings().journal_data_dir) / "cli_parse_failures"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = utcnow().strftime("%Y%m%dT%H%M%S")
    (out_dir / f"{stamp}_{page_id}.txt").write_text(raw_text)


@dataclass
class PageInput:
    """One page to transcribe: its id (its result comes back under it) and
    its picture as JPEG bytes -- pictures aren't saved, see page_image.py."""

    page_id: str
    jpeg: bytes
    languages: list[str]
    # A file claude -p can read the picture from as it stands, when there
    # is one: an original that is the picture (page_image.unchanged_original)
    # on the data volume the claude_cli container shares. Never deleted.
    file_path: str | None = None

    @classmethod
    def for_page(cls, page, languages: list[str]) -> "PageInput":
        original = unchanged_original(page)
        shared = original is not None and Path(original).resolve().is_relative_to(Path(get_settings().journal_data_dir).resolve())
        return cls(page_id=page.id, jpeg=page_jpeg(page), languages=languages, file_path=original if shared else None)


def _image_block(jpeg: bytes) -> dict:
    data = base64.standard_b64encode(jpeg).decode()
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}


def _build_request(page: PageInput, model: str) -> dict:
    lang_note = f" The expected languages on this page are: {', '.join(page.languages)}." if page.languages else ""
    return {
        "custom_id": page.page_id,
        "params": {
            "model": model,
            "max_tokens": 4096,
            "system": [
                {
                    "type": "text",
                    "text": TRANSCRIPTION_PROMPT + lang_note,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": [{"role": "user", "content": [_image_block(page.jpeg)]}],
        },
    }


def split_into_batches(pages: Iterable[PageInput], model: str) -> Iterator[list[PageInput]]:
    """Groups pages into batches so none exceeds the 256MB cap, accounting
    for base64 overhead on the images. Yields each batch as soon as it's
    full, so a lazily-built `pages` (each one's picture rendered as it's
    reached) only ever holds one batch's pictures in memory at a time.
    """
    current: list[PageInput] = []
    current_bytes = 0

    for page in pages:
        size = len(page.jpeg) * IMAGE_SIZE_OVERHEAD
        if current and current_bytes + size > MAX_BATCH_PAYLOAD_BYTES * 0.9:  # headroom for prompt/overhead
            yield current
            current, current_bytes = [], 0
        current.append(page)
        current_bytes += size
    if current:
        yield current


class TranscriptionDisabledError(RuntimeError):
    """Raised when something tries to actually spend on transcription
    while the admin's transcription_enabled setting is still off. A
    deliberate, server-side gate -- not just a frontend button left
    unbuilt -- so nothing fires real API spend by accident while the
    pipeline is still being built/tested.
    """


def require_transcription_enabled(owner_id: str | None) -> None:
    settings = get_settings(owner_id)
    if not settings.transcription_enabled:
        raise TranscriptionDisabledError(
            "Transcription is currently disabled for this project's admin. "
            "Enable it in Settings once you're ready to start spending on real transcription."
        )


class UploadUnconfirmed(RuntimeError):
    """A batch upload whose outcome isn't known: Anthropic may or may not
    have created the batch (see BatchEngine.submit)."""


class BatchEngine:
    """Engine A: Message Batches API."""

    def __init__(self, owner_id: str | None = None):
        """`owner_id` is the project's `credential_owner_id` -- whichever
        admin's Anthropic key pays for this batch, not whoever happens to
        be calling (the worker polls/collects with no logged-in user at
        all).
        """
        settings = get_settings(owner_id)
        self._client = anthropic.Anthropic(api_key=settings.anthropic_api_key)

    # Never retried, and never waited on longer than this: the client
    # library retries a timed-out request twice by default, and an upload
    # that timed out after Anthropic had accepted it would come back as a
    # second batch -- every page paid for twice (audit #26).
    SUBMIT_TIMEOUT_SECONDS = 600

    def submit(self, pages: list[PageInput], model: str) -> str:
        """Raises the client's own error when Anthropic answered no (a 4xx:
        nothing was created), and UploadUnconfirmed for everything else --
        a timeout, a dropped connection, a server error, an answer that
        couldn't be read -- since then the batch may exist all the same."""
        requests = [_build_request(p, model) for p in pages]
        client = self._client.with_options(max_retries=0, timeout=self.SUBMIT_TIMEOUT_SECONDS)
        try:
            batch = client.messages.batches.create(requests=requests)
            return batch.id
        except anthropic.APIStatusError as exc:
            if 400 <= exc.status_code < 500 and exc.status_code != 408:
                raise
            raise UploadUnconfirmed(f"Anthropic answered {exc.status_code}: {exc}") from exc
        except Exception as exc:
            raise UploadUnconfirmed(f"{type(exc).__name__}: {exc}") from exc

    def batches_created_since(self, since: datetime) -> list[dict]:
        """Every batch on this key created at or after `since` (naive UTC),
        newest first, which is the order Anthropic lists them in. Free:
        nothing is billed for listing."""
        found = []
        for batch in self._client.messages.batches.list(limit=100):
            created = batch.created_at.astimezone(timezone.utc).replace(tzinfo=None)
            if created < since:
                break
            counts = batch.request_counts
            found.append(
                {
                    "id": batch.id,
                    "created_at": created,
                    "ended": batch.processing_status == "ended",
                    "archived": batch.archived_at is not None,
                    "requests": counts.processing + counts.succeeded + counts.errored + counts.canceled + counts.expired,
                }
            )
        return found

    def result_ids(self, api_batch_id: str) -> set[str]:
        """The custom_ids (page IDs) in a finished batch's results. Free:
        the results were already paid for when they were made."""
        return {entry.custom_id for entry in self._client.messages.batches.results(api_batch_id)}

    def poll(self, api_batch_id: str) -> str:
        batch = self._client.messages.batches.retrieve(api_batch_id)
        return batch.processing_status  # in_progress | ended | canceling | ...

    def cancel(self, api_batch_id: str) -> None:
        """Stops any request in this batch that hasn't started yet --
        whatever had already completed by this moment is still billed and
        still shows up normally through poll/collect once the batch's
        processing_status reaches 'ended' (cancellation doesn't make it
        skip that transition, just stops it from doing more work first).
        """
        self._client.messages.batches.cancel(api_batch_id)

    def collect(self, api_batch_id: str) -> list[dict]:
        """Returns [{"custom_id", "status", "transcription", "error",
        "tokens_in", "tokens_out"}] for each finished request. Results
        are downloadable for 29 days — collect promptly.

        `entry.result` is a typed SDK object, not a dict -- on
        "succeeded" its `.message.content` is a list of content blocks
        (normally one text block), not a ready-made dict, and that
        block's `.text` is the model's raw response text, which still
        needs JSON parsing (and may be ```-fenced -- see
        _parse_transcription_json). Caller treats "transcription": None
        as not-billed/needs-retry the same way it already treats a
        non-"succeeded" status.
        """
        results = []
        for entry in self._client.messages.batches.results(api_batch_id):
            result = entry.result
            transcription = None
            error = None
            tokens_in = tokens_out = tokens_cache_write = tokens_cache_read = None
            if result.type == "succeeded":
                text_blocks = [b.text for b in result.message.content if b.type == "text"]
                usage = result.message.usage
                tokens_in = usage.input_tokens
                tokens_out = usage.output_tokens
                tokens_cache_write = usage.cache_creation_input_tokens
                tokens_cache_read = usage.cache_read_input_tokens
                try:
                    transcription = _parse_transcription_json("".join(text_blocks))
                except (json.JSONDecodeError, IndexError):
                    transcription = None
            elif result.type == "errored" and getattr(result, "error", None) is not None:
                # Anthropic's own reason this one request failed --
                # previously discarded entirely, just reset to "ready"
                # with nothing recorded about why.
                error = getattr(result.error, "message", None) or str(result.error)
            results.append(
                {
                    "custom_id": entry.custom_id,
                    "status": result.type,
                    "transcription": transcription,
                    "error": error,
                    "tokens_in": tokens_in,
                    "tokens_out": tokens_out,
                    "tokens_cache_write": tokens_cache_write,
                    "tokens_cache_read": tokens_cache_read,
                }
            )
        return results


@contextmanager
def _shared_picture_file(page: PageInput) -> Iterator[str]:
    """claude -p reads the page's picture from a file, inside the
    claude_cli container -- which mounts the same data volume (read-only).
    An original that is the picture is used where it is; otherwise the
    picture goes in a folder of its own under the data dir's tmp/ (there
    at the same path), removed once the call returns. claude -p may read
    only the picture's folder (claude_cli's `--add-dir`), so a folder of
    its own means this one picture, not other pages' (audit #36)."""
    if page.file_path is not None:
        yield page.file_path
        return
    folder = Path(get_settings().journal_data_dir) / "tmp" / uuid.uuid4().hex
    folder.mkdir(parents=True)
    path = folder / f"{page.page_id}.jpg"
    path.write_bytes(page.jpeg)
    try:
        yield str(path)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class CliEngine:
    """Engine B: `claude -p` on a Pro plan, via the claude_cli service.

    `claude` is a Node CLI, never installed in this (Python) image, and
    `/data` here is a Docker-managed named volume with no host path the
    bare binary could run against anyway -- so this always has to cross a
    network hop to the service that actually owns the binary and the
    matching `/data` mount (see claude_cli/app.py and docker-compose.yml).
    One subprocess call per page there; this class is a thin HTTP client
    around it, otherwise unchanged from when it ran that subprocess
    locally -- same envelope-unwrap, same UsageLimitError semantics.
    """

    def __init__(self, owner_id: str | None = None):
        """`owner_id` is the project's `credential_owner_id`, same meaning
        as BatchEngine's -- whichever admin's uploaded claude_credentials_file
        pays for this (in Pro/Max usage, not API spend). The file itself
        never leaves the claude_cli service's /secrets mount; this class
        only ever sends the owner_id, which that service maps to the
        right credential on its own (see claude_cli/app.py's
        _home_dir_for).
        """
        settings = get_settings(owner_id)
        if not os.path.exists(settings.claude_credentials_file):
            raise RuntimeError(
                "No Claude Pro/Max credential uploaded for this admin -- upload one in "
                "Settings before using the claude -p engine."
            )
        self._owner_id = owner_id
        self._base_url = settings.claude_cli_base_url

    def transcribe_one(self, page: PageInput, model: str | None = None) -> dict:
        lang_note = f" Expected languages: {', '.join(page.languages)}." if page.languages else ""
        prompt = TRANSCRIPTION_PROMPT + lang_note

        # Which way a call fails decides whether it may have cost anything
        # (audit #9): CliUnreachableError means nothing was sent;
        # CliCallError means a call went out, or may have, and failed.
        with _shared_picture_file(page) as image_path:
            try:
                resp = httpx.post(
                    f"{self._base_url}/transcribe",
                    json={"owner_id": self._owner_id, "prompt": prompt, "image_path": image_path, "model": model},
                    timeout=130,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                raise CliUnreachableError(f"couldn't reach claude_cli: {exc!r}") from exc
            except httpx.HTTPError as exc:
                # Sent, but no answer came back (a read timeout, a dropped
                # connection): claude may well have run.
                raise CliCallError(f"claude -p call for {page.page_id} didn't finish: {exc!r}") from exc
        if resp.status_code != 200:
            # claude_cli answers 500 when claude runs past its own 120 s limit.
            raise CliCallError(f"claude_cli answered {resp.status_code} for {page.page_id}: {resp.text[:300]}")
        result = resp.json()

        failure = cli_failure(result)
        if failure is not None:
            if is_usage_limit(failure):
                raise UsageLimitError(failure)
            raise CliCallError(f"claude -p failed for {page.page_id}: {failure}")

        # `--output-format json` wraps the actual response in a CLI
        # metadata envelope ({"result": "...", "usage": {...}, "total_cost_usd": ...,
        # ...}) -- the transcription JSON itself is a *string* inside
        # "result", not the top-level object, and that string is
        # typically fenced in ```json ... ``` even though the prompt
        # asks for bare JSON. Confirmed empirically against real pages
        # before this fix: without unwrapping both layers, this returned
        # the CLI envelope itself as if it were the transcription,
        # which doesn't match TRANSCRIPTION_PROMPT's schema at all and
        # would have silently broken flagging/stitch for every CLI-
        # engine run.
        envelope = json.loads(result["stdout"])
        try:
            return _parse_transcription_json(envelope["result"])
        except (json.JSONDecodeError, KeyError):
            # Confirmed live: an occasional malformed response (an
            # unescaped quote in transcribed text broke JSON parsing)
            # used to just vanish once the caller caught and skipped the
            # page -- there was no way to actually look at what went
            # wrong afterward. The caller still skips/retries the page;
            # this just makes sure the raw text survives somewhere for
            # whoever wants to look at it.
            _log_parse_failure(page.page_id, envelope.get("result", ""))
            raise


def cli_failure(result: dict) -> str | None:
    """The error text of a claude_cli `/transcribe` or `/verify` result
    ({"stdout", "stderr", "returncode"}), or None if the call worked.
    The one place that reads these: CliEngine, the worker's heartbeat and
    Settings' "Check it works" all go through it.

    claude -p reports its own errors in the stdout JSON envelope's
    "result" with `is_error: true`, and stderr empty (confirmed live
    2026-12-08). Reading only stderr is what made audit 2026-12-15 #8:
    `/verify` passed back an empty reason, and a usage limit was filed as
    a broken credential.
    """
    stdout = result.get("stdout") or ""
    try:
        envelope = json.loads(stdout)
    except json.JSONDecodeError:
        envelope = None
    is_error = isinstance(envelope, dict) and bool(envelope.get("is_error"))
    if result.get("returncode") == 0 and not is_error:
        return None
    reported = str(envelope.get("result") or "").strip() if is_error else ""
    message = reported or (result.get("stderr") or "").strip() or stdout.strip()[:500]
    return message or f"claude -p exited with code {result.get('returncode')} and no message"


# claude -p's wording for a Pro/Max plan limit. Older versions said
# "Claude AI usage limit reached|<time>"; 2.1.197 (read out of its own
# binary, 2026-12-19) says "You've hit your session limit · resets 3pm"
# (or weekly / Opus / Sonnet limit), "You've reached your Fable 5 limit",
# or "You're out of extra usage" -- none of which the old "usage limit" /
# "rate limit" check matched. 2.1.353 (same check, later that day) adds
# "You've hit your limit", "You've hit your monthly spend limit" and
# "out of usage credits".
_USAGE_LIMIT = re.compile(
    r"usage limit|rate limit|you['’]ve (?:hit|reached) your\b|out of (?:extra usage|usage credits)", re.IGNORECASE
)


def is_usage_limit(message: str | None) -> bool:
    """Whether a failed claude -p call's error text is a plan usage limit
    -- it clears by itself -- rather than a real problem."""
    return bool(message and _USAGE_LIMIT.search(message))


def record_cli_check(owner_id: str, result: dict) -> dict:
    """Applies one claude_cli `/verify` result to this admin's settings,
    for both the worker's heartbeat and Settings' "Check it works":

    - it worked: clear any recorded credential error and usage limit;
    - a usage limit: record when, so run_batch_auto_submit waits out its
      cooldown and then probes and resumes by itself. It also clears a
      credential error, since a limit message proves the credential
      signs in. (Filing a limit as a credential error paused auto-submit
      for about 21 hours on 2026-12-18, until "Check it works" was
      clicked -- audit #8.);
    - anything else: record it as the credential error, which pauses cli
      auto-submit until it's fixed.

    Returns {"ok", "detail", "usage_limit"} for Settings to show.
    """
    from datetime import datetime

    from app.config import write_overrides

    failure = cli_failure(result)
    if failure is None:
        write_overrides({"cli_credential_error": None, "cli_usage_limit_hit_at": None}, owner_id)
        return {"ok": True, "detail": None, "usage_limit": False}
    if is_usage_limit(failure):
        write_overrides({"cli_credential_error": None, "cli_usage_limit_hit_at": utcnow().isoformat()}, owner_id)
        return {"ok": False, "detail": failure, "usage_limit": True}
    write_overrides({"cli_credential_error": failure}, owner_id)
    return {"ok": False, "detail": failure, "usage_limit": False}


class UsageLimitError(RuntimeError):
    """Raised by CliEngine when the Pro plan's shared usage limit is hit.
    Callers should stop the chunk cleanly and resume later without losing
    progress on pages already processed.
    """


class CliUnreachableError(Exception):
    """CliEngine couldn't reach the claude_cli service, so no claude -p
    call was made and nothing was used up. Not the page's fault: callers
    stop and try again later without counting it against the page."""


class CliCallError(RuntimeError):
    """A claude -p call went out (or may have) and failed: claude reported
    an error, it timed out, or claude_cli broke mid-call. It may have used
    plan usage, so callers count it against the page and stop after a few
    in a row (see batch_submit.MAX_CLI_FAILURES_IN_A_ROW)."""
