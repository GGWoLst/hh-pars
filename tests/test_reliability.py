from src.reliability import CHECK, RELIABLE, SUSPICIOUS, assess
from src.sources import GETMATCH, HABR, HH, TRUDVSEM


def test_verified_hh_employer_with_good_rating_and_salary_is_reliable() -> None:
    result = assess(
        name="Python-разработчик",
        employer="Acme",
        source=HH,
        salary_from=200000,
        signals={"verified": True, "employer_id": "1", "rating": 4.4, "reviews": 120},
    )
    assert result.score == 85
    assert result.level == RELIABLE
    assert "проверенный работодатель hh.ru" in result.reasons
    assert "хороший рейтинг 4.4 (120 отз.)" in result.reasons


def test_scam_title_without_company_is_suspicious() -> None:
    result = assess(
        name="Удалённый заработок без вложений, подработка",
        employer=None,
        source=HH,
        signals={"verified": False},
    )
    assert result.level == SUSPICIOUS
    assert result.score == 0
    assert result.reasons[0] == "компания не указана"
    assert any(reason.startswith("в названии: заработок") for reason in result.reasons)


def test_developer_title_is_not_a_scam_word() -> None:
    result = assess(name="Разработчик", employer="Acme", source=GETMATCH, signals={})
    assert not any(reason.startswith("в названии") for reason in result.reasons)


def test_unrealistic_salary_for_no_experience() -> None:
    result = assess(
        name="Junior Python",
        employer="Acme",
        source=HH,
        salary_to=350000,
        signals={"verified": True, "employer_id": "1"},
        experience="noExperience",
    )
    assert "зарплата не по рынку для «без опыта»" in result.reasons
    assert result.score == 50


def test_low_rating_needs_enough_reviews() -> None:
    few = assess(name="QA", employer="X", source=HABR, signals={"rating": 2.0}, has_salary=False)
    rated = assess(
        name="QA",
        employer="X",
        source=HH,
        signals={"employer_id": "1", "rating": 2.5, "reviews": 40},
    )
    assert "низкий рейтинг 2.0" in few.reasons  # у Хабра числа отзывов нет — верим рейтингу
    assert "низкий рейтинг 2.5 (40 отз.)" in rated.reasons
    hidden = assess(
        name="QA",
        employer="X",
        source=HH,
        signals={"employer_id": "1", "rating": 1.0, "reviews": 2},
    )
    assert not any("рейтинг" in reason for reason in hidden.reasons)


def test_trudvsem_registry_and_agency() -> None:
    result = assess(
        name="Программист",
        employer='ООО "Ромашка"',
        source=TRUDVSEM,
        salary_from=90000,
        signals={"registered": True, "hr_agency": True},
    )
    assert result.score == 75
    assert "кадровое агентство" in result.reasons


def test_vacancy_found_before_checks_is_scored_by_title_and_company_only() -> None:
    result = assess(name="Python-разработчик", employer="Acme", source=HH)
    assert result.score == 50
    assert result.level == CHECK
    assert result.reasons == ["нет данных площадки (вакансия найдена до проверок)"]
