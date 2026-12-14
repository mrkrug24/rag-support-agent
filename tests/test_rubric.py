"""4 проверки на независимых формулировках"""
from rubric import source_check
from score import fact
from verify_artifacts import verify_keys

NOTE = {"source": "version_history@v1", "text": "Количество версий Business — 100."}


def test_equivalent_reordering_and_incorrect_value():
    assert fact("Business: 100 версий", "Количество сохраняемых версий файла для бизнес-тарифа составляет 100.")["passed"]
    assert not fact("Business: 100 версий", "Хранится 200 версий по плану Business.")["passed"]


def test_missing_required_exception():
    expected = "Business: 90 дней; 80 дней в пределах срока, если корзину не очищали вручную"
    assert not fact(expected, "90 дней. 80 дней еще в пределах срока, файл можно восстановить.")["passed"]


def test_source_is_independent_of_correct_fact_and_brackets():
    text = "Business — 100 версий. Источник version_history@v1"
    assert source_check({"version_history"}, text, "", {"documents": [NOTE]})["passed"]
    unrelated = {"source": "roles@v1", "text": "Администратор управляет участниками."}
    assert not source_check({"version_history"}, "Business — 100 версий. roles@v1", "",
                            {"documents": [NOTE, unrelated]})["passed"]
    assert not source_check({"version_history"}, "Business — 200 версий. version_history@v1", "",
                            {"documents": [NOTE]})["passed"]


def test_release_rejects_missing_or_duplicate_keys():
    expected = {("example", 1), ("example", 2)}
    assert verify_keys(list(expected), expected)
    assert not verify_keys([("example", 1)], expected)
    assert not verify_keys([("example", 1), ("example", 1), ("example", 2)], expected)
