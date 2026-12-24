import ast

from pathlib import Path

import pytest

import utils.strings

from utils.strings import LOCALES_DIR, PLACEHOLDER, closest, load, translate


ROOT = Path(__file__).parent.parent
ENGLISH = load("en-US")


def placeholders(text: str) -> set[str]:
    return set(PLACEHOLDER.findall(text))


def lookups() -> list[ast.Call]:
    sources = list(ROOT.glob("*.py"))
    for folder in ("capture", "cards", "stages", "resources", "utils", "vs"):
        sources += (ROOT / folder).rglob("*.py")

    calls = []
    for path in sources:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            if node.func.id == "translate":
                calls.append(node)
    return calls


# The GUI's build catches a wrong key or argument because it generates a member per key. Here
# nothing would until that message comes up.
def test_every_lookup_names_an_english_key_with_its_placeholders():
    used = set()
    for call in lookups():
        key = call.args[0]
        assert isinstance(key, ast.Constant), ast.unparse(call)
        assert key.value in ENGLISH, key.value
        assert {keyword.arg for keyword in call.keywords} == placeholders(ENGLISH[key.value]), (
            key.value
        )
        used.add(key.value)

    assert used == set(ENGLISH)


def test_translations_keep_the_english_keys_and_placeholders():
    for path in LOCALES_DIR.glob("*.json"):
        language = path.stem
        for key, text in load(language).items():
            if text:
                assert key in ENGLISH, f"{language}: {key}"
                assert placeholders(text) == placeholders(ENGLISH[key]), f"{language}: {key}"


def test_a_translation_falls_back_to_english_key_by_key(monkeypatch):
    """Every other test runs in English, and this is the only run that builds the strings of
    another language. A crash there would hit those users when main.py imports."""
    japanese = load("ja-JP")

    def load_with_gaps(language):
        table = load(language)
        if language == "ja-JP":
            del table["NO_INPUT_FILES"]
            table["KEY_WITH_MANY_FILES"] = ""
        return table

    monkeypatch.setattr(utils.strings, "load", load_with_gaps)
    monkeypatch.setenv("CHARLOTTE_LANG", "ja-JP")
    utils.strings.strings.cache_clear()
    try:
        assert translate("PIPE_ONLY_WITH_CAPTURE") == japanese["PIPE_ONLY_WITH_CAPTURE"]
        assert translate("NO_INPUT_FILES") == ENGLISH["NO_INPUT_FILES"]
        assert translate("KEY_WITH_MANY_FILES") == ENGLISH["KEY_WITH_MANY_FILES"]
    finally:
        utils.strings.strings.cache_clear()


@pytest.mark.parametrize(
    "requested, expected",
    [
        ("de-AT", "de-DE"),
        ("zh-HK", "zh-TW"),
        ("zh-SG", "zh-CN"),
        ("pt-PT", "pt-BR"),
        ("en-GB", "en-US"),
        ("fr-FR", None),
    ],
)
def test_a_language_without_its_own_file_takes_the_closest_one(requested, expected):
    assert closest(requested, ["en-US", "de-DE", "zh-CN", "zh-TW", "pt-BR"]) == expected
