"""Регрессии схем и маршрутизации"""
import pytest
from pydantic import ValidationError
from nimbus.agent import file_check
from nimbus.domain import Ticket
from nimbus.search import vector
from nimbus.tools import INPUTS, plan


def test_vectors_are_reproducible():
    assert vector("История версий") == vector("История версий")
    assert vector("История версий") != vector("Срок корзины")


def test_tool_arguments_cannot_select_another_tenant():
    with pytest.raises(ValidationError):
        INPUTS["get_account"].model_validate({"tenant_id": "borealis"})
    with pytest.raises(ValidationError):
        INPUTS["get_service_status"].model_validate({"service_id": "../../admin"})
    with pytest.raises(ValidationError):
        Ticket.model_validate({"service_id": "upload", "subject": "Сбой", "description": "Сбой загрузки",
                               "priority": "P1", "user_id": "boris"})


def test_over_limit_uses_changed_document_data():
    doc = {"title": "Размер файла", "text": "Размер файла: Team — 1250 МиБ.", "source": "special@v5"}
    assert "1300 МиБ превышает лимит Team 1250 МиБ" in file_check("На Team допустимы 1300 МиБ?", [doc], [])
    assert "1250 МиБ укладывается в лимит Team 1250 МиБ" in file_check("На Team допустимы 1250 МиБ?", [doc], [])


def test_status_intent_requires_trusted_service_lookup():
    actions = plan("Сейчас работает вход в NimbusDesk?")
    assert actions[:2] == [("get_account", {}), ("get_service_status", {"service_id": "auth"})]
    assert not plan("Подготовь обращение. В поиске не появляется переименованный файл.")


def test_general_rule_and_actual_account_take_different_paths():
    assert plan("На каком пакете услуг подключена наша команда?") == [("get_account", {})]
    general = plan("Каков лимит выгрузки для тарифа Team?")
    assert [name for name, _ in general] == ["search_knowledge"]
