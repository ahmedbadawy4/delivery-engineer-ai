import pytest

from delivery_engineer_ai.config import Settings
from delivery_engineer_ai.guard import ChangeRejected, check_changes, is_protected

S = Settings()


def change(path="service/main.py", action="update", content="x = 1\n"):
    item = {"path": path, "action": action}
    if content is not None:
        item["content"] = content
    return item


def test_a_normal_change_is_accepted():
    result = check_changes([change(), change("tests/t.py", "create")], S)
    assert [(c.path, c.action) for c in result] == [
        ("service/main.py", "update"),
        ("tests/t.py", "create"),
    ]


def test_delete_needs_no_content():
    (result,) = check_changes([change("old.txt", "delete", None)], S)
    assert result.action == "delete" and result.content is None


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "../outside.txt",
        "a/../../b",
        "a//b",
        "./a",
        "a\\b",
        ".git/config",
        "",
        "   ",
        "a\x00b",
        "x" * 300,
    ],
)
def test_bad_paths_are_rejected(path):
    with pytest.raises(ChangeRejected):
        check_changes([change(path)], S)


@pytest.mark.parametrize("path", [".gitlab-ci.yml", ".gitlab/ci/deploy.yml"])
def test_ci_files_are_protected(path):
    with pytest.raises(ChangeRejected, match="protected"):
        check_changes([change(path)], S)


def test_a_similar_name_is_not_protected():
    assert not is_protected("docs/.gitlab-ci.yml.md", S.protected_paths)
    assert not is_protected(".gitlab-ci.yml.bak", S.protected_paths)
    assert check_changes([change(".gitlab-ci.yml.bak", "create")], S)


def test_the_protected_list_is_configurable():
    custom = Settings(protected_paths=("charts/app/values-production.yaml",))
    with pytest.raises(ChangeRejected, match="protected"):
        check_changes([change("charts/app/values-production.yaml")], custom)
    assert check_changes([change(".gitlab-ci.yml")], custom)


def test_allowed_prefixes_limit_where_the_model_can_write():
    limited = Settings(allowed_prefixes=("service/", "tests/"))
    assert check_changes([change("service/a.py")], limited)
    with pytest.raises(ChangeRejected, match="outside the allowed"):
        check_changes([change("charts/values.yaml")], limited)


@pytest.mark.parametrize(
    "raw",
    [None, [], "x", [1], [{"path": "a", "action": "rename", "content": "x"}]],
)
def test_malformed_input_is_rejected(raw):
    with pytest.raises(ChangeRejected):
        check_changes(raw, S)


def test_too_many_files():
    with pytest.raises(ChangeRejected, match="too many"):
        check_changes([change(f"f{i}.txt", "create") for i in range(11)], S)


def test_duplicate_paths():
    with pytest.raises(ChangeRejected, match="twice"):
        check_changes([change("a.txt"), change("a.txt", "delete", None)], S)


def test_content_rules():
    with pytest.raises(ChangeRejected, match="full new file content"):
        check_changes([change("a.txt", "create", None)], S)
    with pytest.raises(ChangeRejected, match="binary"):
        check_changes([change("a.bin", "create", "a\x00b")], S)
    with pytest.raises(ChangeRejected, match="larger"):
        check_changes([change("big.txt", "create", "x" * 100_001)], S)
    assert check_changes([change("ok.txt", "create", "x" * 100_000)], S)


def test_size_is_counted_in_bytes_not_characters():
    # 40,000 characters of 3 bytes each is 120,000 bytes.
    with pytest.raises(ChangeRejected, match="larger"):
        check_changes([change("t.txt", "create", "€" * 40_000)], S)
