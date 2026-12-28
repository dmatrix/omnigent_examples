"""Executable spec for the short-form copy limits, and who owns them.

**The drift this prevents.** The X thread length was stated in two places that
disagreed: ``agents/social_writer/config.yaml`` said "exactly 3 tweets. No more
than 3", while ``skills/blog-style/SKILL.md`` said "3-5 posts". Both reach the
writer -- the config is its prompt, and the skill triggers on "derive social
copy" -- so the looser number was always available as justification. The
supervisor duly described a staged thread as "5 tweets".

Nothing but a test keeps two prose documents in step, so the limits are parsed
out of both and compared. The config is treated as authoritative: it is the
prompt the writer actually runs on.

The staged artifacts are checked too, because a limit nobody measures is a
suggestion. Those checks skip rather than fail when no copy is staged, so the
suite still passes on a clean tree.

Run it either way::

    python examples/content_factory/tests/test_social_copy_limits.py
    pytest examples/content_factory/tests/

Stdlib only.
"""

from __future__ import annotations

import re
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent
WRITER = EXAMPLE_ROOT / "agents" / "social_writer" / "config.yaml"
SKILL = EXAMPLE_ROOT / "skills" / "blog-style" / "SKILL.md"
SOCIAL = EXAMPLE_ROOT / "artifacts" / "social"

#: The agreed limits. Change these only alongside both documents.
MAX_TWEETS = 3
MAX_TWEET_CHARS = 240
LINKEDIN_WORDS = (100, 200)

#: Tweet numbering, in every form the writer has produced: a bare ``1/``,
#: ``**1/**``, and ``**1/3**`` -- the last carrying a denominator and sitting
#: on its own line with the body beneath it. ``social_writer`` is told only to
#: use a "numbering prefix", never an exact shape, so each of these is a legal
#: reading of its brief and the parser is what has to keep up.
#:
#: Matching only one form silently found zero tweets in a re-staged file, and
#: every staged check below passed vacuously -- a false green is worse than a
#: failure, which is why :func:`_tweets` refuses to return nothing for a
#: non-empty file. The trailing ``(?:\s|$)`` is what admits the own-line form.
_TWEET = re.compile(r"^\s*(?:\*\*)?(\d+)/(?:\d+)?(?:\*\*)?(?:\s|$)", re.M)


def _tweets(path: Path) -> list[tuple[int, str]]:
    """``(number, body)`` per tweet, or raise if the file cannot be parsed."""
    text = path.read_text(encoding="utf-8")
    marks = list(_TWEET.finditer(text))
    if not marks:
        raise AssertionError(
            f"{path.name}: no numbered tweets found. Either the file is not a "
            f"thread or the numbering format changed again; fix the parser "
            f"rather than letting these checks pass on nothing."
        )
    out = []
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[mark.end():end].split("---")[0].strip()
        out.append((int(mark.group(1)), body))
    return out


def _staged(variant: str) -> list[Path]:
    if not SOCIAL.is_dir():
        return []
    return sorted(SOCIAL.glob(f"*-{variant}.md"))


# ── the two documents must agree ───────────────────────────────────────────


def test_the_writer_prompt_states_the_tweet_cap():
    text = WRITER.read_text(encoding="utf-8")
    assert f"exactly {MAX_TWEETS} tweets" in text
    assert f"No more than {MAX_TWEETS}" in text


def test_the_skill_states_the_same_tweet_cap():
    """This is the file that used to say 3-5 and win."""
    text = SKILL.read_text(encoding="utf-8")
    assert f"Exactly {MAX_TWEETS} posts" in text
    assert "3–5 posts" not in text and "3-5 posts" not in text


def test_no_document_permits_more_than_the_cap():
    """Any surviving range that tops out above the cap is drift."""
    for path in (WRITER, SKILL):
        text = path.read_text(encoding="utf-8")
        section = text.split("X thread", 1)[-1][:400] if "X thread" in text else text
        for lo, hi in re.findall(r"(\d+)\s*[–-]\s*(\d+)\s*(?:posts|tweets)", section):
            assert int(hi) <= MAX_TWEETS, f"{path.name} allows up to {hi} posts"


def test_the_linkedin_word_range_agrees():
    lo, hi = LINKEDIN_WORDS
    writer = WRITER.read_text(encoding="utf-8")
    skill = SKILL.read_text(encoding="utf-8")
    assert f"{lo} to {hi} words" in writer
    assert f"{lo} to {hi} words" in skill, "the skill used to say 200-300"


def test_the_skill_points_at_the_authoritative_source():
    """So the next person editing it knows which file wins."""
    assert "agents/social_writer/config.yaml" in SKILL.read_text(encoding="utf-8")


# ── the staged artifacts must obey them ───────────────────────────────────


def test_staged_x_threads_are_within_the_cap():
    for path in _staged("x"):
        tweets = _tweets(path)
        assert len(tweets) <= MAX_TWEETS, (
            f"{path.name} has {len(tweets)} tweets (limit {MAX_TWEETS})")


def test_staged_tweets_are_numbered_contiguously_from_one():
    for path in _staged("x"):
        nums = [n for n, _ in _tweets(path)]
        assert nums == list(range(1, len(nums) + 1)), f"{path.name}: {nums}"


def test_staged_tweets_respect_the_character_limit():
    """The rule the writer traded away once: it compressed four tweets into
    three by concatenating two of them, producing a 433-character tweet that
    met the count limit and broke this one."""
    for path in _staged("x"):
        for number, body in _tweets(path):
            assert len(body) <= MAX_TWEET_CHARS, (
                f"{path.name} tweet {number} is {len(body)} chars "
                f"(limit {MAX_TWEET_CHARS})")


def test_the_last_tweet_carries_the_link():
    """Both documents require the final post to carry the CTA."""
    for path in _staged("x"):
        tweets = _tweets(path)
        last = tweets[-1][1]
        assert "[BLOG_URL]" in last or "http" in last, (
            f"{path.name} last tweet has no link: {last[:80]!r}")


def test_staged_linkedin_posts_are_within_the_word_range():
    lo, hi = LINKEDIN_WORDS
    for path in _staged("linkedin"):
        words = len(path.read_text(encoding="utf-8").split())
        assert lo <= words <= hi, f"{path.name} has {words} words (want {lo}-{hi})"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok   {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  FAIL {name}: {exc}")
    print(f"\n{'FAILED' if failures else 'all passed'} ({failures} failure(s))")
    raise SystemExit(1 if failures else 0)
