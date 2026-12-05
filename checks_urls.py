from code_review_engine import InputError, is_git_url, redact, validate_git_url

for url in [
    "https://github.com/org/repo.git",
    "git@github.com:org/repo.git",
    "ext::sh -c touch% /tmp/x",
    "ftp://user:SECRET@example.com/repo",
    "--upload-pack=x",
]:
    try:
        print("ACCEPT", validate_git_url(url))
    except InputError as err:
        print("REFUSE", err)

print(redact("fatal: unable to access 'https://user:SECRET@host/r.git/'"))
print([is_git_url(a) for a in ["./repo", "repo.zip", "C:\\repo", "git@h:o/r.git"]])