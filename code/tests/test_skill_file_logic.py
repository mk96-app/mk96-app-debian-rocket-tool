"""The AI skill shipped with the app: its frontmatter and the API terms it must teach."""

import re
from pathlib import Path

SKILL = Path(__file__).resolve().parents[2] / "skills" / "mk96-rocket-chat" / "SKILL.md"


def _split(text: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines()
    assert lines[0] == "---"
    end = lines.index("---", 1)
    fields = {}
    for line in lines[1:end]:
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields, "\n".join(lines[end + 1 :])


def test_skill_frontmatter_is_valid_for_claude_and_codex():
    fields, body = _split(SKILL.read_text(encoding="utf-8"))
    assert fields["name"] == "mk96-rocket-chat" == SKILL.parent.name
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", fields["name"])
    assert 0 < len(fields["description"]) <= 1024
    assert len(SKILL.read_text(encoding="utf-8").splitlines()) < 120
    for term in (
        "/v1",
        "sessions/current",
        "rooms/available",
        "rooms/requests",
        "Idempotency-Key",
        ".token",
        "untrusted",
        "displayName",
        "detail",
    ):
        assert term in body, term


def test_skill_reuses_one_literal_idempotency_key_per_message():
    _fields, body = _split(SKILL.read_text(encoding="utf-8"))
    # A key generated inside the command would change on every retry.
    assert "uuid4()" not in body and "Idempotency-Key: <key" in body
