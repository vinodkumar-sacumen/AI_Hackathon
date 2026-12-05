from __future__ import annotations

import pytest

from code_review_engine import InputError, is_git_url, redact, validate_git_url


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/org/repo.git",
        "ssh://git@github.com/org/repo.git",
        "git@github.com:org/repo.git",
        "file:///srv/repo",
    ],
)
def test_allowed_urls_pass_unchanged(url):
    assert validate_git_url(url) == url


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("ext::sh -c touch% /tmp/x", "::"),  # Git would run the command
        ("fd::3", "::"),
        ("https::example.com/repo", "::"),  # looks like https, but Git reads it as a helper
        ("ftp://example.com/repo", "scheme 'ftp'"),
        ("--upload-pack=touch /x", "not a valid Git URL"),  # would be read as an option
    ],
)
def test_risky_urls_are_refused(url, message):
    with pytest.raises(InputError, match=message):
        validate_git_url(url)


def test_redact_hides_user_and_password():
    text = "fatal: unable to access 'https://user:SECRET@host/repo.git/'"
    assert redact(text) == "fatal: unable to access 'https://***@host/repo.git/'"


def test_error_message_never_shows_the_password():
    with pytest.raises(InputError) as err:
        validate_git_url("ftp://user:SECRET@example.com/repo")
    assert "SECRET" not in str(err.value)
    assert "ftp://***@example.com/repo" in str(err.value)


@pytest.mark.parametrize(
    "arg", ["https://github.com/org/repo.git", "git@github.com:org/repo.git", "ext::sh"]
)
def test_urls_take_the_git_path(arg):
    assert is_git_url(arg)


@pytest.mark.parametrize("arg", ["./repo", "repo.zip", "C:\\repo", "/home/me/repo"])
def test_local_paths_do_not_take_the_git_path(arg):
    assert not is_git_url(arg)
