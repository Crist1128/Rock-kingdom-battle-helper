"""配队和局内共鸣录入共用的取值。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Magic = Literal["wish", "heal", "leader"]
Bloodline = Literal[
    "普通", "火", "水", "草", "冰", "电", "毒", "翼", "地", "虫", "龙",
    "幽灵", "武", "机械", "恶", "萌", "幻", "光", "首领", "污染",
]


class ResonanceInput(BaseModel):
    """局内补充未知配置，或立即发动非行动型魔法。"""

    model_config = ConfigDict(extra="forbid")
    side: Literal["self", "enemy"] = Field(description="发动方")
    elf_id: str = Field(description="当前场上精灵原始 ID")
    turn_number: int = Field(ge=1, description="操作时的回合")
    magic: Magic = Field(description="全队唯一共鸣")
    bloodline: Bloodline | None = Field(default=None, description="实际血脉")
    form_id: str | None = Field(default=None, description="进化链中的目标首领形态")
    activate: bool = Field(default=False, description="立即发动光合治愈或首领化")
