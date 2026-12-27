"""传动只读预演的 HTTP 输出结构。"""

from pydantic import BaseModel, Field

from app.battle_engine.schema import TransmissionSlot, TransmissionSnapshot


class TransmissionStepOut(BaseModel):
    """一层传动的可解释交换结果。"""

    layer: int = Field(ge=1, description="从回合开始逐层结算的序号")
    mask: str = Field(pattern=r"^[01]{4}$", description="四槽位本层是否有传动层数")
    before_slot_ids: tuple[str, ...]
    after_slot_ids: tuple[str, ...]
    remaining_layers: tuple[int, ...]


class TransmissionPreviewOut(BaseModel):
    """传动预演结果，不代表已经写入战斗或改变技能槽。"""

    initial: TransmissionSnapshot
    final_slots: tuple[TransmissionSlot, ...]
    steps: tuple[TransmissionStepOut, ...]
    exhausted: bool
