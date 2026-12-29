"""配置血脉的保存、继承与对局隔离。"""

import pytest
from sqlalchemy import select

from app.models.battle import BattleElfState
from app.models.static import ElfDefinition, PlayerElfBuild, SkillDefinition
from app.schemas.battle import BattleCreate, LineupElfInput, LineupInput
from app.schemas.player_build import (
    IndividualTalentInput,
    PlayerElfBuildCreate,
    PlayerElfBuildUpdate,
)
from app.services.battle_service import BattleService
from app.services.player_build_service import PlayerElfBuildService
from app.tests import test_team_preset_service as presets

session_factory = presets.session_factory


def test_player_build_bloodline_defaults_and_can_be_overridden(session_factory) -> None:
    with session_factory() as db:
        presets._seed_rules(db)
        db.get(ElfDefinition, "elf_alpha").element_types_json = '["未知", "火", "wing"]'
        service = PlayerElfBuildService(db)
        payload = PlayerElfBuildCreate(
            elf_id="elf_alpha", nature_id="nature_test",
            individual_talent_distribution=IndividualTalentInput(),
        )
        assert service.create_build(payload).bloodline == "火"
        chosen = service.create_build(payload.model_copy(update={"bloodline": "恶"}))
        assert service.get_build(chosen.build_id).bloodline == "恶"
        edit = PlayerElfBuildUpdate(**payload.model_dump())
        edit.bloodline = "首领"
        assert service.update_build(chosen.build_id, edit).bloodline == "首领"
        edit.elf_id, edit.bloodline = "elf_beta", None
        assert service.update_build(chosen.build_id, edit).bloodline == "水"


@pytest.mark.parametrize(("saved", "override", "expected", "element"), [
    (None, None, "火", "fire"), ("恶", None, "恶", "dark"), ("恶", "草", "草", "grass"),
])
def test_lineup_inherits_build_and_creates_matching_wish(
    session_factory, saved, override, expected, element,
) -> None:
    with session_factory() as db:
        presets._seed_rules(db)
        db.get(PlayerElfBuild, "build_alpha").bloodline = saved
        service = BattleService(db)
        battle = service.create_battle(BattleCreate())
        service.setup_lineup(battle.battle_id, LineupInput(self_resonance="wish", elves=[
            LineupElfInput(side="self", elf_id="elf_alpha", build_id="build_alpha",
                           is_active_elf=True, bloodline=override),
            LineupElfInput(side="enemy", elf_id="elf_beta", is_active_elf=True),
        ]))
        lines = {state.side: state.bloodline for state in db.scalars(select(BattleElfState))}
        assert lines == {"self": expected, "enemy": None}
        assert db.get(SkillDefinition, f"core_wish_team_{element}") is not None
        assert PlayerElfBuildService(db).get_build("build_alpha").bloodline == (saved or "火")
