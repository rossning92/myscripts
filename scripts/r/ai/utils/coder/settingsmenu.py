from typing import Any, Literal

from ai.models import DEFAULT_MODEL, Model, get_model, get_model_ids
from utils.menu.jsoneditmenu import JsonEditMenu
from utils.menu.listeditmenu import ListEditMenu
from utils.menu.valueeditmenu import ValueEditMenu

Mode = Literal["chat", "agent", "coder"]


def select_model(current: str) -> str | None:
    menu = ValueEditMenu(
        type={"type": "string", "enum": get_model_ids()},
        value=current,
        prompt="model",
    )
    if menu.value in menu.items:
        menu.set_selected_row(menu.items.index(menu.value))
    menu.exec()
    return None if menu.is_cancelled else menu.value


class SettingsMenu(JsonEditMenu):
    def __init__(self, json_file: str, mode: Mode, model: str | None) -> None:
        self.__mode = mode
        super().__init__(json_file=json_file)
        self.set_prompt(f"{mode} settings")
        if model:
            self.data["model_id"] = get_model(model).id

    def get_default_values(self) -> dict[str, Any]:
        defaults = {
            "generate_title": True,
            "model_id": DEFAULT_MODEL,
        }
        if self.__mode != "chat":
            defaults.update(
                enable_tools=True, mcp=[], skill=True, memory=False, subagent=False
            )
        return defaults

    @property
    def selected_model(self) -> Model | None:
        try:
            return get_model(self.data["model_id"])
        except ValueError:
            # Keep settings accessible if the saved proxy is unavailable.
            return None

    def get_value_str(self, name: str, val: Any) -> str:
        if name == "enable_tools" and val:
            model = self.selected_model
            if model is None or not model.enable_tools:
                return "True (off for this model)"
        return super().get_value_str(name, val)

    def edit_dict_value(self, data: dict[str, Any], name: str):
        if name == "model_id":
            model = select_model(data[name])
            if model is not None:
                data[name] = model
        elif name == "mcp":
            ListEditMenu(
                data[name],
                item_type={
                    "type": "object",
                    "properties": {"command": {"type": "string"}},
                },
                prompt="edit mcp",
            ).exec()
        else:
            super().edit_dict_value(data, name)
