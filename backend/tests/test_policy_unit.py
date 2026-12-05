"""How a managed setting's value is decided (ailabox/policy.py), without a database."""

from __future__ import annotations

import pytest

from ailabox import policy
from ailabox.config import Settings

SETTINGS = Settings()
READ = policy.BY_KEY["ai.read_mail"]
LANGS = policy.BY_KEY["translate.read_languages"]


def test_locked_beats_own_choice_beats_default_beats_built_in() -> None:
    built_in = READ.code_default(SETTINGS)
    # Nothing decided: the built-in default.
    e = policy.resolve(READ, None, {}, SETTINGS)
    assert (e.value, e.locked, e.chosen) == (built_in, False, False)
    # The administrator leaves it to users, with a default.
    each = {"mode": "user", "default": True}
    assert policy.resolve(READ, each, {}, SETTINGS).value is True
    # The user's own choice wins over that default.
    e = policy.resolve(READ, each, {"ai.read_mail": False}, SETTINGS)
    assert (e.value, e.chosen, e.default) == (False, True, True)
    # Set for everyone: locked, whatever the user chose.
    e = policy.resolve(READ, {"mode": "set", "value": True}, {"ai.read_mail": False}, SETTINGS)
    assert (e.value, e.locked, e.chosen) == (True, True, False)
    # A stored choice that no longer fits is ignored.
    assert policy.resolve(READ, each, {"ai.read_mail": "yes"}, SETTINGS).value is True


def test_values_and_policies_are_checked() -> None:
    assert policy.check_value(LANGS, ["EN", "de", "en", "pt-BR"]) == ["en", "de", "pt-br"]
    for bad in ("en", ["e"], ["english!"], ["x"] * 51):
        with pytest.raises(policy.PolicyError):
            policy.check_value(LANGS, bad)
    with pytest.raises(policy.PolicyError):
        policy.check_value(READ, 1)
    aliases = policy.BY_KEY["aliases.create"]
    assert policy.check_policy(aliases, {"domains": "all"}) == {"domains": "all"}
    assert policy.check_policy(aliases, {"domains": ["B.example", "a.example", ""]}) == {
        "domains": ["a.example", "b.example"]
    }
    tokens = policy.BY_KEY["security.api_tokens"]
    assert policy.check_policy(tokens, {"allowed": False}) == {"allowed": False}
    for bad_policy in ({"allowed": "no"}, {"mode": "set", "value": True}, []):
        with pytest.raises(policy.PolicyError):
            policy.check_policy(tokens, bad_policy)
    with pytest.raises(policy.PolicyError):
        policy.check_policy(READ, {"mode": "sometimes"})


def test_every_definition_has_a_built_in_default() -> None:
    for d in policy.DEFINITIONS:
        policy.check_value(d, d.code_default(SETTINGS))
    assert {d.kind for d in policy.DEFINITIONS} == {"preference", "permission"}
