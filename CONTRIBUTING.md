# Contributing

Issues and pull requests are welcome, especially reports from television models that behave differently.

```bash
python -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/pytest
```

A change to the package also adds one file to `changelog.d`, for example `changelog.d/+retry-on-timeout.change.md`, with the line a user reads in the changelog. Please do not write in CHANGELOG.md itself. A check on every pull request says so when the file is missing.

Please add a test for every change in behaviour. The fake Samsung set is in `tests/fake_samsung.py` and the fake `adb` is in `tests/test_androidtv_and_config.py`. If you report a model, please include the output of `couchctl info <device>`.

## Releasing a version

The release is a pull request of its own. It changes `version` in pyproject.toml and gathers the files of `changelog.d` into CHANGELOG.md:

```bash
pip install towncrier
towncrier build --yes --version 1.2.3      # the version in pyproject.toml
```

That writes the section and deletes the files. The lines under "Unreleased" in CHANGELOG.md are from before this folder existed, so the next release moves them under its own version by hand. Once it is merged, a tag with the version (`v1.2.3`) publishes it. The pull request's check and the tag both refuse a version while a file is still in `changelog.d`.

## Writing for this repository

Everything here is public, including commit messages and pull request descriptions. Please write them for a user of the package. Do not name other projects, people or machines that use it, and keep real hostnames, IP addresses, paths and credentials out of code, tests and history (examples use `example.org` and `192.0.2.x`). A check on every pull request looks for terms that must not appear here.
